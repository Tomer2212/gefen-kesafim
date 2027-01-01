# Project Brain: Gefen AI — Budget Reconciliation SaaS

## Context & Purpose
A multi-user SaaS tool for educational budget accounting firms in Israel. The app:
1. Compares school budget execution reports from the "Gefen" system (Israeli Ministry of Education) with internal finance software records (Kesafim2000, PaySchool, SchoolCash) to find discrepancies.
2. Manages a CRM of schools: contact details, divisions (gefen accounts), assigned advisors, check history.

---

## Tech Stack
- **Backend:** Python 3.11+ with FastAPI
- **Frontend:** React (Vite) + Tailwind CSS
- **Auth + Database:** Supabase (PostgreSQL) — ALL persistent data lives here, no exceptions
- **AI Core:** Claude API (`claude-sonnet-4-20250514`) for file processing and reconciliation
- **Data Handling:** Pandas & Openpyxl for Excel/XLS processing

---

## CRITICAL RULE: Supabase is the Single Source of Truth

**Every piece of persistent data — users, schools, contacts, history — lives in Supabase.**

### Adding a field to an existing table → THREE things must happen in sync:
1. **Supabase DB:** `ALTER TABLE public.<table> ADD COLUMN <field> <type>;` — run via Management API (see below)
2. **Backend Pydantic model** (`SchoolIn` etc. in `schools_router.py`): add the field
3. **Frontend state** (`editForm`, `EMPTY_FORM`, `startEdit()`, `IMPORT_FIELD_CONFIG`): add the field

Missing any of these three steps will cause data to be silently dropped.

### Creating a new table → follow the full checklist in "Creating New Tables in Supabase" below.
A new table requires: CREATE TABLE + GRANT (service_role always; authenticated only if frontend accesses it directly) + ENABLE RLS + CREATE POLICY + verify all three layers. Skipping any step causes silent failures or security holes.

---

## Running DB Migrations (Supabase Management API)

You have direct API access to the Supabase project. Use this to run SQL migrations without needing the user to do it manually.

**Credentials (read from `.env` at project root):**
- `SUPABASE_URL` → extract the project ref from it (e.g., `https://nlfzdpzxvkvjojbdzxdr.supabase.co` → ref = `nlfzdpzxvkvjojbdzxdr`)
- `SUPABASE_PAT` → Personal Access Token for the Management API

**How to run a migration:**
```bash
curl -s -X POST "https://api.supabase.com/v1/projects/{ref}/database/query" \
  -H "Authorization: Bearer {SUPABASE_PAT}" \
  -H "Content-Type: application/json" \
  -d '{"query": "ALTER TABLE public.schools ADD COLUMN IF NOT EXISTS my_field TEXT;"}'
```

**How to verify the schema:**
```bash
curl -s -X POST "https://api.supabase.com/v1/projects/{ref}/database/query" \
  -H "Authorization: Bearer {SUPABASE_PAT}" \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = '\''public'\'' AND table_name = '\''schools'\'' ORDER BY ordinal_position;"}'
```

**Always run a verification query after a migration to confirm the column was added.**

---

## Creating New Tables in Supabase (MANDATORY)

> **⚠️ CRITICAL:** Creating a table alone is not enough. Without explicit `GRANT` statements, the table is inaccessible via supabase-js / PostgREST — even if RLS policies exist. **GRANTs and RLS are two independent layers, both required.**
>
> This is especially important from **October 30, 2026**, when Supabase stops granting default access to new tables in existing projects.

### How access works in this project

| Access path | Role | RLS enforced? | Needs explicit GRANT? |
|-------------|------|---------------|-----------------------|
| Backend (FastAPI) via `supabase_client.py` | `service_role` | **No** (bypassed entirely) | **No** — full access by default |
| Frontend via `supabase-js` (direct Data API) | `authenticated` | **Yes** | **Yes** — must GRANT explicitly |
| Unauthenticated users | `anon` | Yes | Only if public access is needed (not applicable here) |

**Tables currently accessed directly from frontend (`authenticated` role):**
- `profiles` — `DashboardPage.jsx` reads/writes `col_order` and `col_visible` via `supabase.from("profiles")`

All other tables are accessed **only via FastAPI** (service_role) and do not require frontend grants.

### Mandatory checklist for every new table

Run all steps via the Management API (curl pattern above). Never skip a step.

**Step 1 — Create the table:**
```sql
CREATE TABLE public.my_table (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at TIMESTAMPTZ DEFAULT now()
  -- ... other columns
);
```

**Step 2 — Grant to `service_role` (defensive; include always):**
`service_role` has `bypassrls=true` and currently gets automatic grants via default ACL, but include this explicitly for future-proofing (the default ACL will change after October 30, 2026):
```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON public.my_table TO service_role;
```

**Step 3 — Grant to `authenticated` (CRITICAL — only if frontend accesses this table directly):**
If all access goes through FastAPI, **skip this step**. Without this grant, `supabase.from("my_table")` calls from the frontend will fail with a 42501 error. Only include the operations the frontend actually needs.
```sql
-- Read-only from frontend:
GRANT SELECT ON public.my_table TO authenticated;

-- Read + write from frontend:
GRANT SELECT, INSERT, UPDATE, DELETE ON public.my_table TO authenticated;
```

**Step 4 — Enable RLS:**
```sql
ALTER TABLE public.my_table ENABLE ROW LEVEL SECURITY;
```
RLS must always be enabled. Without it, any authenticated user who has a GRANT can read all rows.

**Step 5 — Create RLS policies:**
Policies control *which rows* are accessible. They are evaluated only after the GRANT passes — so both layers must be correct.
```sql
-- Example: users see only their own rows
CREATE POLICY "my_table_select" ON public.my_table
  FOR SELECT TO authenticated
  USING (auth.uid() = user_id);

CREATE POLICY "my_table_write" ON public.my_table
  FOR ALL TO authenticated
  USING (auth.uid() = user_id)
  WITH CHECK (auth.uid() = user_id);
```
Adapt the policies to the actual business rules (role-based, school-based, etc.).

**Step 6 — Verify all three layers:**
```bash
# 1. Check grants
curl -s -X POST "https://api.supabase.com/v1/projects/{ref}/database/query" \
  -H "Authorization: Bearer {SUPABASE_PAT}" -H "Content-Type: application/json" \
  -d '{"query": "SELECT grantee, privilege_type FROM information_schema.role_table_grants WHERE table_schema = '\''public'\'' AND table_name = '\''my_table'\'' AND grantee IN ('\''anon'\'', '\''authenticated'\'', '\''service_role'\'') ORDER BY grantee, privilege_type;"}'

# 2. Check RLS is enabled
curl -s -X POST "https://api.supabase.com/v1/projects/{ref}/database/query" \
  -H "Authorization: Bearer {SUPABASE_PAT}" -H "Content-Type: application/json" \
  -d '{"query": "SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = '\''public'\'' AND tablename = '\''my_table'\'';"}'

# 3. Check policies exist
curl -s -X POST "https://api.supabase.com/v1/projects/{ref}/database/query" \
  -H "Authorization: Bearer {SUPABASE_PAT}" -H "Content-Type: application/json" \
  -d '{"query": "SELECT policyname, cmd, roles, qual FROM pg_policies WHERE schemaname = '\''public'\'' AND tablename = '\''my_table'\'';"}'
```

Expected results:
- `service_role` → SELECT, INSERT, UPDATE, DELETE ✓
- `authenticated` → whichever privileges were granted ✓
- `rowsecurity` → `true` ✓
- At least one policy per operation type (SELECT / INSERT / UPDATE / DELETE) ✓

---

## Database Schema (Supabase / PostgreSQL)

### `profiles` — users (extends auth.users)
```sql
id UUID PRIMARY KEY (references auth.users)
email TEXT
full_name TEXT
role TEXT  -- 'owner' | 'manager' | 'advisor'
delegate_approvals_to_managers BOOLEAN
created_at TIMESTAMPTZ
```

### `schools` — one row per school
```sql
id UUID PRIMARY KEY
name TEXT
symbol TEXT              -- סמל מוסד (5-6 digits)
city TEXT
authority TEXT           -- בעלות (e.g. עירייה, ממלכתי)
district TEXT            -- מחוז (e.g. תל אביב, ירושלים)
stage TEXT               -- 'yesodi' | 'beinayim' | 'tikkon' | 'sheshshnati' | 'other'
                         -- SERVER-MAINTAINED MIRROR of the school's gefen_accounts (gefen_accounts.derive_stage) — never written
                         -- directly (update_school / update-request approval drop it). 'sheshshnati' = a separate elyona-only
                         -- account + a separate non-elyona account; it still drives every six-year behavior (contacts,
                         -- coordinators, meetings, tasks, rounds). Shown in the UI as the account list ("חשבונות במערכת גפן").
ministry_stage TEXT      -- "שלב מוסד" as the Ministry of Education defines it — DESCRIPTIVE ONLY, never drives logic.
                         -- Stored as the Hebrew string: יסודי בלבד | חט"ב בלבד | עליונה בלבד | יסודי וחט"ב | חט"ב + עליונה | יסודי ועליונה | יסודי חט"ב ועליונה | אחר
                         -- (list: frontend/src/constants/ministryStages.js, mirrored in task_logic.MINISTRY_STAGE_OPTIONS)
ministry_stage_other_text TEXT -- free text, only meaningful when ministry_stage = 'אחר'
-- "פרטי מוסד" descriptive fields (backend/school_profile_fields.py ↔ frontend/src/constants/schoolProfileFields.js,
-- edit tiles in components/SchoolProfileFieldTiles.jsx shared by SchoolPage/AddSchoolPage/admin modal). Stored as the
-- Hebrew string; 'אחר' carries free text in <field>_other_text. Also columns of school_directory (COPY_FIELDS).
education_type TEXT      -- סוג חינוך: רגיל | מיוחד | אחר  (+ education_type_other_text)
legal_status TEXT        -- מעמד משפטי: רשמי | פטור | מוכר שאינו רשמי | תרבותי-ייחודי | אחר  (+ legal_status_other_text)
teaching_language TEXT   -- שפת לימודים: עברית | ערבית | אנגלית | יידיש | אחר  (+ teaching_language_other_text)
founded_year SMALLINT    -- שנת ייסוד: 4 digits starting with 1 or 2 (CHECK 1000–2999; SchoolIn validator)
-- The 3 select columns have DB CHECKs (listed values only, both tables) — a data load must map to the list or 'אחר' + text.
finance_software TEXT    -- 'kesafim2000' | 'payscool' | 'schoolcash' | 'other'
finance_software_other_text TEXT -- free-text software name, only meaningful when finance_software = 'other'
address TEXT
school_phone TEXT
notes TEXT
restrict_access_to JSONB -- null = all advisors; array of profile UUIDs = restricted
extra_contacts JSONB     -- additional contacts beyond the 3 standard roles
advisor_pending_types TEXT[] -- יועץ מלווה "טרם הוגדר": gefen/current/district saved with no advisor (advisor_pending.py)
org_id UUID              -- tenant identifier (FK → organisations or similar)
status TEXT              -- 'active' (client) | 'directory' (org copy of a directory school) | 'entity' (district/ownership card)
                         -- | 'pending_deletion' (recycle bin — only schools the directory doesn't know). 'deleted' is legacy, never written.
deleted_at TIMESTAMPTZ   -- set when status = 'pending_deletion'
-- Contact: principal
principal_name TEXT
principal_phone TEXT
principal_email TEXT
-- Contact: secretary
secretary_name TEXT
secretary_phone TEXT
secretary_email TEXT
-- Contact: finance contact
finance_contact_name TEXT
finance_contact_phone TEXT
finance_contact_email TEXT
created_at TIMESTAMPTZ
```

### `gefen_accounts` — "חשבונות במערכת גפן" (0-3 per school per ACADEMIC YEAR; the source of truth for how checks split)
```sql
-- gefen_accounts = the school's CATALOG: one row per division_type it ever had (never deleted
-- for a removed account — its checks stay as an archive tab, and re-adding revives it)
id UUID PRIMARY KEY                 -- what check_logs.gefen_account_id points to
school_id UUID (FK → schools)
covers TEXT[]       -- grade layers: 'yesodi' | 'chativa' | 'elyona'
division_type TEXT  -- derived from covers: elyona only → 'tikkon'; elyona + another → 'combined';
                    -- yesodi only → 'yesodi'; else → 'beinayim'. ('other' = legacy rows only)
                    -- 'combined' is legacy too (2026-11-30): elyona must be its own account
                    -- (validate_covers_list / validateCoversList reject a mix — report codes only tell
                    -- elyona from not-elyona). Old combined rows are still read (archive tabs, old checks).
custom_label TEXT, finance_software TEXT, tmura_model BOOLEAN, created_at TIMESTAMPTZ
UNIQUE(school_id, division_type)  -- holds for every valid set of accounts (tests/test_gefen_accounts.py)

-- school_year_admin_data.year_gefen_accounts JSONB  [{division_type, covers}] = the YEAR's list
-- NULL inherits the latest earlier year with a value; [] = explicitly no accounts
```
- **One module:** `backend/gefen_accounts.py` (mirrored by `frontend/src/constants/gefenAccounts.js` — keep in sync). `resolve_year_accounts[_bulk]` (fallback for a school with no year value: catalog rows, else what `stage` implies), `year_view` → `{active, archived}` (archived = catalog accounts not active that year that have checks of it).
- **Saved only via `PUT /schools/{id}/accounts?academic_year=Y`** (`_replace_gefen_accounts`): validates; dropping or re-kinding an account needs `confirm_removal` from a manager (409 `confirm_removal` with check counts → `GefenAccountsRemovalModal`; an advisor gets 403 `needs_manager` and the card offers an update request keyed `gefen_accounts@<year>` = account labels, applied on approval). Later years that inherit Y are frozen to their value first, and with no earlier explicit year the earliest is pinned — a past year's edit never leaks. Logs a virtual `gefen_accounts` field in `school_activity`.
- **`schools.stage` mirrors the CURRENT year's accounts** (`DEFAULT_ACADEMIC_YEAR`; never written directly — `update_school` / update-request approval drop it) and keeps driving every six-year behavior. After bumping `DEFAULT_ACADEMIC_YEAR`, re-derive it for schools whose new year differs.
- **Per year:** "בדיקות"/"יעדים" tabs (`SchoolPage.jsx` `yearView` from `GET /schools/{id}/gefen-accounts`; archive tabs are read-only — no new check / added file; `analyze_router` rejects a check on an inactive account with `inactive_account`), year-closure sections, person-task targets (task year), dashboard rows / admin column (`year_gefen_accounts` added by `list_schools`). Control letters (per year): the year's accounts + any division with a letter of that year. The field has NO year selector of its own: on the school card it shows/edits the card's academic year (the main top-left selector); the admin modal and AddSchoolPage save it for `DEFAULT_ACADEMIC_YEAR`, like their "פרטי ליווי" fields.
- **Files → account:** report codes only tell elyona ("tikkon") from not ("beinayim"); `resolve_bucket_account` maps a file to the tab's account when it fits, else the only fitting account — two non-elyona accounts are told apart only by the tab; an unmappable two-file upload stops with `gefen_division_ambiguous`. **A combined doch (rows of both divisions) — alone or with other doch files — of a school whose two divisions are separate accounts is always checked per division** (`_needs_combined_gefen_split`): after the file pre-check (run on the uploaded files; `gefen_two_divisions` exempts them from the tab-division check) it is rewritten as one raw doch per division (`_split_combined_gefen_files`: a division-only code decides, other rows go with the block they sit in; a real row between the blocks stops with a clear message) and the regular split runs. Each check lists the uploaded files it came from (`_split_display_files` — the file links download by name); the split files are stored as `split_gefen_files` so `_restore_zihuy_paths` restores them for classification. In any split, a single plan file is checked against its own division's doch only, and an update (`update_log_id`) updates the check and its sibling of the same upload (`_split_update_targets`, by `summary.split_batch_id`) instead of adding two new checks. One combined account receiving both files = one check. A combined account's dashboard gaps sum every stage's combos.

### `advisor_schools` — junction: which advisors see which schools
```sql
advisor_id UUID (FK → profiles)
school_id UUID (FK → schools)
PRIMARY KEY (advisor_id, school_id)
```

### `check_logs` — history of reconciliation runs
```sql
id UUID PRIMARY KEY
school_id UUID (FK → schools)
gefen_account_id UUID (FK → gefen_accounts)
run_by UUID (FK → profiles)
run_at TIMESTAMPTZ
period TEXT
finance_file_name TEXT
gefen_file_names TEXT[]
in_finance_not_gefen_count INT
in_gefen_not_finance_count INT
summary JSONB
rows_finance_not_gefen JSONB
rows_gefen_not_finance JSONB
activity JSONB  -- [{run_id, user_id, at, kind: 'created'|'updated', files: {tikhnun[], gefen[], finance}}] — written by _record_check_activity (non-fatal); one event per run_id; shown in the "מבצע הבדיקה" column
```

### `year_closure_notes` — signed notes in the school card's "סגירת שנה" tab
```sql
id UUID PRIMARY KEY
school_id UUID (FK → schools, ON DELETE CASCADE)
academic_year TEXT
scope TEXT          -- 'parents' | 'authority' | 'gefen'
division_type TEXT  -- only for scope='gefen'
budget_name TEXT    -- only for scope='gefen'
author_id UUID      -- FK → profiles; NULL = legacy note migrated with no known author
is_legacy BOOLEAN
content TEXT        -- plain text (summary columns, @-mention detection)
content_html TEXT   -- RichNoteEditor formatting, sanitized by sanitize_rich_html; NULL = legacy plain note
created_at TIMESTAMPTZ
updated_at TIMESTAMPTZ
```
Every user (owner/manager included) may edit/delete only their own notes; a NULL-author note is deletable by the owner only. The tab (`SchoolYearClosureTab.jsx`) uses the meeting notes' `RichNoteEditor` + explicit save (שמור / Ctrl+S, "לשמור את השינויים?" on leaving, one open note per tab; leaving it — another tab, the year selector, another page — asks too, via `leaveGuardRef` joined into SchoolPage's single `useBlocker`, since a router uses only its last blocker) and asks before ✕ deletes; the shared dialogs/footer live in `components/meetings/noteDialogs.jsx`. Tagging (@Full Name) sends a `closure_mention` notification (`_notify_closure_note_mentions`, pref `notify_closure_mention`, newly-tagged users only) linking to `/school/{id}?tab=closure&year=Y&note=N`, which outlines the note. Unsaved edits are backed up in localStorage (`meetingNoteDrafts.js` → `closureDraftKey` / `findClosureDrafts`, per user + school + year, area in `meta`) and offered for restore, like meeting notes.

**No access to a school (e.g. tagged in a note of a school one doesn't accompany):** `GET /schools/{id}` answers an advisor without access with 403 `detail = {code: "no_school_access", message, school_name}` (the card-permission 403 stays a plain string), and `SchoolPage` shows "אין לך גישה לבית הספר ..." instead of the card-permission screen; `MeetingNotesWindow` shows the same explanation on a 403. Keep both messages saying WHY — never a bare "failed". Prevention: the @-mention list of both note surfaces comes from `meetings/mentionAccess.js` → `useMentionUsers(schoolId)`, which marks users missing from `GET /schools/{id}/users-with-access` as `no_access` ("אין גישה לבית הספר" under the name in `RichNoteEditor`; tagging still allowed). Both mention notification types show the note's start (`data.note_preview`, plus `area_label` for `closure_mention`) under the title — `components/NotePreview.jsx`, used by `NotificationsPage` and `NotificationToast`. The old free-text columns `school_year_admin_data.closure_parents_notes` / `closure_authority_notes` and `gefen_year_closures.notes` are a **server-maintained summary** (newest first, `dd/mm/yy HH:MM · name: content` per line) rewritten by `_sync_closure_notes_summary` — never write them directly; the dashboard/admin columns and task field-conditions read them.

**"מערכת גפן" sections (`GET /schools/{id}/gefen-closures`):** check-derived (division, budget) combos from `check_metrics`, PLUS a default "גפן" section per division of the school's `stage` (`_default_gefen_divisions`: sheshshnati → beinayim + tikkon; empty/other stage → one `division_type='general'` section titled just "גפן"), so a school can be closed before any check. The stage wins for "גפן": a check-derived "גפן" combo outside the stage's divisions is hidden unless it already has a status/notes (a saved "גפן" section never disappears). A school whose checks show פל"ג instead of גפן (in that division, or anywhere when no check of the year has גפן) gets no default "גפן" section. Default sections are virtual — no row until a status/note is saved. `DashboardPage.jsx`'s `defaultGefenDivisions` mirrors the backend helper — keep them in sync. The dashboard's "סגירת שנה גפן" rows (`gefenClosureRowDivisions`) also include every saved "גפן" section with a status (the card's `saved_gefen`), and under a goal filter a school with no check gets those same rows (never `school.stage`, which matches no section).

### `control_letters` — "מכתב בקרה" (one row per school + division + ACADEMIC YEAR)
```sql
id UUID PRIMARY KEY
school_id UUID (FK → schools)
division_type TEXT
academic_year TEXT NOT NULL   -- UNIQUE(school_id, division_type, academic_year)
received_date DATE, days_to_answer INT, status TEXT, notes TEXT
original_letter_storage_key / _file_name, response_letter_storage_key / _file_name TEXT
updated_at TIMESTAMPTZ
```
- **Per year since 2026-11-29** (before that one row per division, so editing in one year showed in every year; all 13 rows then were moved to תשפ"ו). Every read filters `academic_year`: the card tab (`ControlLetterTab.jsx`, the card's year selector), the dashboard (`list_schools`' year), ניהול → בתי ספר (`control_letters` on each `GET /schools/year-admin-data` entry, the admin year selector), task conditions (`task_logic._fetch_schools_and_meetings` — the task's year).
- **A year's letter is editable only after that year ends** (from Sep 1 of the next year): a year's control letter arrives only after the year is over. `academic_years.has_academic_year_ended` ↔ `academicYears.js hasAcademicYearEnded` + `controlLetterLockedMessage` (hover text on the disabled controls, pointing to the previous year). The server enforces it on every write (409 `control_letter_year_open`); downloading a file is always allowed. A request with no `academic_year` (a tab loaded before letters were per year) means the latest ended year (`latest_ended_academic_year`), never the live locked one. Storage keys: `control-letters/{school}/{start year}/{division}/{kind}/…`.

### אזור אישי → "ראשי" — personal dashboard (`routers/personal_router.py`, `/personal`, `components/personalHome/*`)
- **The default tab of אזור אישי** (`ProfilePage` `home`): four `RoundQuadrants` panels (layout key `personalHomeLayout`) — יומן (top right), שיחות היום (`/calls/my-calls`), משימות פעילות (`/person-tasks/mine` minus archived, `PersonTasksTable`), פתקים.
- **Everything under `/personal` is the CALLER's own** (user id from the JWT, every query by `user_id` + `org_id`; another user's row → 404). Both tables service_role only, deny-all RLS.
- **`personal_notes`:** at most `NOTES_LIMIT` (20) per user at once — done notes count until deleted (decided 2026-12-18: the list is a working list, not an archive). Counted under `booking_locks(["notes:{user}"])`. New notes on top; `PUT /personal/notes/order` = the active list's order; done notes below, newest-done first; `DELETE /personal/notes/done` clears them.
- **Note reminders (⏰, 2026-12-20):** `personal_notes.remind_at` / `reminded_at`, set through `PATCH /personal/notes/{id}` `{remind_at}` (future only; null = remove). Sent as a `personal_note_reminder` bell notification (title תזכורת לפתק: "<note>", `note_text` = the whole note; the bell row's end expands it, the rest of the row / the popup open `/profile?tab=home&note=<id>`, which outlines the note — `NotePreview.noteReminder*`) by `backend/personal_note_reminders.py` inside the 5-minute `tasks-recompute-progress` cron (claimed by `reminded_at IS NULL` — never twice; a failed insert releases it), so it may come a few minutes late (the window says so). Marking a note done cancels its reminder (un-marking doesn't restore it); deleting the note deletes it.
- **Panels swap places** by dragging a panel's title onto another (`RoundQuadrants swappable` — opt-in, the round dashboard doesn't use it; the order is saved in the layout's `order`, reset by "איפוס תצוגה"). The calendar's color legend is a "?" hover popover next to "+ הוסף" (`PerformanceLegend stacked`); ניהול → ביצועים keeps the inline legend.
- **`personal_calendar_events`:** `kind='general'` = a plain event ("חופשה"): with an Outlook connection written to the user's own calendar (`graph_client.create_user_event`, never `calendar_event_index` / subscriptions) and SHOWN from Outlook (the row only links `external_event_id`; an unlinked row — failed write — is shown from here); without a connection it lives here. `kind='office_work'` = "עבודה כללית" (work outside a meeting, details ≥10 chars, future times allowed — decided 2026-12-18): never written to Outlook, shown in "בפועל" here and in ניהול → ביצועים via `GET /performance/office-work`.
- **`GET /personal/calendar`:** planned = the user's Outlook (`list_user_events`, a meeting's event marked `meeting_id` through `calendar_event_index`); without a connection = the user's scheduled/completed meetings with a time + local general events. Actual = offline work (`get_offline_work_for_advisor` with the caller's id) + office work; calls come from `/calls/my-calls` in the browser.
- **`GET /calendar/freebusy` for an advisor (decided 2026-12-18):** their own calendar in full; anyone else's only as busy times (`subject` "תפוס", `private` true — `calendar_router._busy_view_for`), enough for the overlap warning / busy-day colors. Owners/managers see every calendar as is (ביצועים).
- **Editing an Outlook event made outside the app** (`PATCH/DELETE /personal/outlook-events/{id}`, decided 2026-12-18: full edit): only in the caller's own mailbox (`get_user_event` — another mailbox's id is a 404), never a meeting's event (409 `meeting_event` — a meeting changes only through the meeting), a recurring one (409 `recurring`) or one with attendees / not organized by the user (409 `attendees`).
- **Double-click a meeting** → `MeetingPopup` (`calendarDialogs.jsx`) = `MeetingsTable meetings={[m]}` with `clientSurface="personal"` — a fourth meetings surface, the same component; a meetings change that applies to "all three surfaces" applies here too. A meeting created from a calendar slot uses `components/meetings/newMeeting.js` `createPersonalMeeting(..., {prefill})` (shared with PersonalMeetingsTab; end = the card's `meeting_duration_<type>`, else an hour).
- **Block colors (both screens, `PerformanceDayCard` + shared `PerformanceLegend`):** in "מתוכנן" a meeting takes its status color (`MEETING_STATUS_COLORS`), any other event is blue; in "בפועל" calls and independent work are purple (a call with a phone icon), "עבודה כללית" cyan. The status comes from `backend/planned_meetings.py` (event → meeting via `calendar_event_index`), which also adds the advisor's meetings Outlook doesn't return (a cancelled one is "free"; a failed sync has no event) — in `/personal/calendar` and in `/calendar/freebusy?raw=true` for a caller who sees the calendar in full.
- **ביצועים summary rows:** זמן שיחות / זמן עבודה אופליין / עבודה כללית / סה"כ. **Every minute of an employee's day counts once** (decided 2026-12-18, `PerformanceDayCard.countedMinutes`): calls first, then independent work on meetings, then "עבודה כללית" — so a call of another meeting/number inside independent work, two overlapping entries of different meetings, and general work overlapping either are never counted twice. Blocks are drawn as reported; only the sums change. (Inside ONE meeting, `offline_work_split` already cuts independent work around that meeting's calls.) Server rows → day-card items only through `components/performance/performanceItems.js` (shared by both screens).

### `meeting_activity` — per-meeting activity log ("תיעוד פעילות")
```sql
id UUID PRIMARY KEY
meeting_id UUID      -- NO FK on purpose: the log outlives a deleted meeting
school_id UUID, org_id UUID
actor_id UUID        -- NULL for school (public booking link) / system / Outlook
actor_type TEXT      -- 'user' | 'school' | 'system' | 'outlook'
source TEXT          -- school_card | personal | admin | status_popup | import | import_remap | booking_link | task_booking_link | outlook | auto_complete | calls_sync | user_transfer | NULL
action TEXT          -- created | updated | deleted | moved_year | reassigned_school | advisor_joined | note_added/edited/deleted | offline_added/edited/deleted | summary_uploaded | request_resolved | request_reopened
changes JSONB        -- {field: {from, to}} — only tracked fields that really changed
snapshot JSONB       -- tracked fields after the action
meta JSONB           -- note content, offline entry, task_id, Outlook calendar owners, …
created_at TIMESTAMPTZ
```
service_role only (no `authenticated` grant; RLS on with a deny-all policy). Written exclusively via `backend/meeting_activity.py` → `log_meeting_activity` / `log_meeting_activity_bulk` (always non-fatal). Read via `GET /schools/{id}/meetings/{mid}/activity`, which merges consecutive same-actor/same-source `updated` events within 10 min and synthesizes a `legacy` "created" row (from `meetings.created_by/created_at/created_via/booking_token_id`) for meetings that predate the log. **Any new code path that writes `meetings` (or meeting notes / offline work / summary) MUST call `log_meeting_activity` after its write** — read the before-state with `meeting_activity.fetch_tracked` first. An `updated` with no real change is dropped automatically, so calling it on every autosave is fine. Frontend meeting create/PUT/PATCH calls send an `X-Client-Surface` header (`school_card` / `personal` / `admin` / `status_popup`) so the log can say where a change came from — keep sending it from any new meetings surface (`MeetingsTable` takes a `clientSurface` prop).

### Client types — districts & ownerships ("סוג לקוח: מחוזות / בעלויות") (`backend/client_entities.py`, `routers/clients_router.py`, `/client/:id`)
- **A district/ownership client = an ordinary `schools` row** with `client_type` `'district'|'ownership'` (`'school'` for every real school), `status='entity'` (never `active`), `name` stored ready to show ("מחוז דרום" — `client_entities.display_name`; the bare name is in `district`/`authority`), `entity_key` (district name / Ministry ownership **code**, `UNIQUE(org_id, client_type, entity_key)`), `is_client` ("לקוח של הארגון"). Same trick as the directory copies: every list filters `status='active'`, so a card never reaches the school tab, tasks, rounds, collection, agent; every single-school meeting path (MeetingRow, notes, offline, calls "בפועל", Outlook, `meeting_activity`, `get_meetings_stats`) works unchanged. **Any new list of schools must keep filtering `status='active'`** (or exclude both `directory` and `entity`).
- **Catalog:** the 8 districts (`client_entities.DISTRICTS` = the school card's "מחוז" list; frontend `constants/clientEntities.js` `DISTRICT_OPTIONS` — the only copies) and SQL `ownership_catalog()` (directory ownerships with 2+ schools or a local authority — 570; EXECUTE service_role only). A card row is created lazily by `POST /clients/adopt` (opening it, or picking it in a meeting picker).
- **Home screen:** "סוג לקוח:" tabs in `DashboardPage.jsx` (default always בתי ספר) → `ClientEntitiesTable.jsx` over `GET /clients?type&scope=clients|all` (`clients` = marked + any with meetings this year). Shares the header filter/sort with the school table via `components/table/columnFilters.jsx`; column prefs in `profiles.client_tables_prefs`.
- **Permissions:** marking a client — owner/manager (`PATCH /clients/{id}/client-list`), an advisor submits an update request `{is_client}`. Contacts (`extra_contacts` only, no coordinator/gefen-files columns) — `PUT /clients/{id}/contacts` with `can_edit_school_directly` (no advisor assignment needed: every org user sees every card), else an update request. Both log `school_activity` (source `client_card`).
- **Meetings:** created from the card, and from the personal/admin tabs (`SchoolPickerModal includeClientEntities` → "מחוזות"/"בעלויות" tabs) — never from a school card. Server rules: `reminder_enabled` always false (`_org_reminders_default_on`), `send_due_reminders` skips them, `meeting_service_type` only `gefen`/`current` (400 otherwise), `reassign-school` never crosses school ↔ entity. `/meetings/all` + `/my` return `school_client_type` and the label ("מחוז X") as `school_name`; `MeetingsTable` `hideReminderColumn` / `entityMode`.
- **Picker (`SchoolResultsList`, shared by every school-picking window):** one tab per client type — "בתי ספר" = the caller's client schools, plus (2+ typed characters, debounced `GET /directory/picker`) matching directory schools tagged "מהמאגר", never duplicated; with `includeClientEntities` also "מחוזות" / "בעלויות" (catalog loaded once per page, clients first). No separate "הלקוחות שלנו" / "מהמאגר" tabs.
- **Calls:** the card's "שיחות" tab uses `GET /schools/{id}/calls` + `CallsTable` (`cardNoun` for row texts) unchanged — calls are matched by the `extra_contacts` phones and by manual links. A call can be linked to a district/ownership: `CallRow`'s "שייך שיחה" and `UnknownCallPopup` pass `includeClientEntities` (the server already accepts any org row). `PUT /clients/{id}/contacts` normalizes phones to the local form ("972…" / dashes → "0…", like `ClientPage.normalizePhone` — a contact saved from `UnknownCallPopup` keeps the provider's form) and validates them (`ContactIn`: 9-10 digits starting with 0, mirrored by `ClientPage.phoneError`) and re-attributes past calls to meetings when a phone changes (`_resync_school_meetings_after_contact_change`). `ClientPage` reads `?tab=info|meetings|calls`, and `SchoolPage`'s redirect keeps the query.

### National school directory — "מאגר בתי ספר" (`backend/school_directory.py`, `routers/directory_router.py`, `/school-directory`)
- **`school_directory`**: the Ministry of Education's official file (public fields only), written ONLY by the superadmin upload (preview → publish, ניהול מערכת → "מאגר בתי ספר"). No org ever writes to it. Entries absent from a new file get `missing_since`, never deleted.
- **An org's copy is an ordinary `schools` row with `status='directory'`**, created on the org's first action (`adopt`: opening the card, a meeting picked "מהמאגר", the org's own import). Every list filters `status='active'`, so copies never reach the dashboard, admin, tasks, rounds, agent or collection; single-school paths (card, meetings, checks, reminders, calls) work as usual. "הוסף לרשימת הלקוחות" / "החזר למאגר" (`POST /directory/client-list/{id}`, manager+) flip it to/from `active`. **Any new list query of schools must keep filtering `status='active'`** (or explicitly exclude `directory`).
- **"+ הוסף בית ספר" goes through the directory** (`AddSchoolChooserModal.jsx`, from the dashboard and ניהול → בתי ספר): `SchoolResultsList` in `addMode` (nothing listed until typed, clients tagged "כבר לקוח", a small "הוסף בית ספר ידנית" link → the old blank add: `/school/new` / the admin modal). A directory pick is adopted and opens `/school/{id}?onboard=1` → the card's **onboarding mode** (`SchoolPage` `onboarding` + `DirectoryOnboardingPanel.jsx`; also opened by the banner's "הוסף לרשימת הלקוחות"): edit mode with drafts for client status (required), service type and — for an advisor — the accompanying advisors; "שמור והוסף לרשימת הלקוחות" saves the card, then `POST /directory/client-list/{id}` `{action: add, client_status, service_type, typed_advisors}`. Org without the directory → straight to the manual add.
- **Adding = one permission, one set of mandatory fields:** `can_add_school` (owner always) gates both the manual add and `client-list` add ("return" stays manager+). While a copy is still `status='directory'`, `can_add_school` also lets an advisor save its card and accounts (`_can_complete_directory_copy`); once it is a client the regular edit rules apply. The mandatory fields are the manual add's — a meeting coordinator per slot (`_slots_for_school`) and, for an active client, an accompanying advisor per active service type — enforced server-side by `schools_router._require_onboarding_complete` and written by `_apply_onboarding` (also used by `POST /schools/` with the optional `onboarding` block, which `AddSchoolPage` sends for an advisor). `OnboardingIn` also carries each type's `meeting_allocation_*` / `meeting_duration_*` — an advisor sets them only while adding (manual add, "מהמאגר" panel, Excel import — decided 2026-12-25); changing them later stays manager+ — or an advisor who edits the card directly (below). Same for `order_method` (+ `_other_text`) and `order_amount_gefen` ("אמצעי הזמנה" / "מחיר כולל מע\"מ", Excel import, decided 2026-12-27; `directory_router` reads `ClientListIn` with `getattr(..., None)` since it doesn't carry them). An advisor with `can_add_school` picks the accompanying advisors from all org users (`GET /schools/users/mentionable`), and may pick someone else; the advisor who adds also gets access (`advisor_schools`) as before. Typed advisor ids are validated to the caller's org.
- **`school_directory_links`** ties a school to its entry (separate table, so linking an org's existing schools changes none of their columns); `UNIQUE(org_id, directory_id)` makes adopt race-safe. `base` = the directory values the org last accepted — a field the org changed is one that differs from `base` (normalize_for_compare); the 1ב refresh flow (auto-update untouched fields, ✓/✗ questions to owner+managers for changed ones) builds on it.
- **Per org:** `organizations.directory_enabled` — default true, on for every org (the directory is meant for all orgs); the superadmin toggle is only an emergency off-switch. `list_schools(ids=…)` returns directory copies only when asked by id — the meetings screens use it (`useMeetingDirectorySchools`) for contacts of meetings with directory schools. `create_school` links a new school whose symbol is in the directory.
- **A directory school is never locked (2026-11-26):** deleting a client school (`DELETE /schools/{id}`, an approved delete request) goes through `schools_router._soft_delete_school`: linked to the directory (or its symbol is there → linked) → `school_directory.return_to_directory` (status `directory`, `restrict_access_to` cleared, every meeting/detail kept; "הוסף לרשימת הלקוחות" brings it back); only a school the directory doesn't know goes to the recycle bin (`pending_deletion`, owner restore). `adopt` turns a leftover recycle-bin copy of a directory school back into a directory copy instead of refusing. "החזר למאגר" uses the same `return_to_directory`. Its button (owner/manager, `SchoolDirectoryBanner`) opens `ReturnToDirectoryDialog`, fed by the read-only `GET /directory/client-list/{id}/return-impact` (future scheduled meetings — they keep their reminders — open booking links — `booking_requests.open_link_count` — and who the cleared access restriction limited the card to); a failed check never blocks the move. `return_to_directory` also closes the school's live booking links (`closed_message` = `NOT_NEEDED_LINK_CLOSED_MESSAGE`, decided 2026-12-30 — also on delete; queued task messages with such a link are skipped); returning the school to the client list doesn't reopen them — a new send from the task mints a new link. The past-meetings import (`POST /schools/meetings/import/historical-schools`) takes unknown schools from the directory by symbol (`not_in_directory` = stays a problem) — no "historical" recycle-bin stubs any more (the 70 old ones were migrated by `migrate_historical_stubs.py`).
- **"+ הוסף בית ספר" = one window on both screens (2026-12-25):** the home screen and ניהול → בתי ספר open the same `AddSchoolMethodChooser` (מהמאגר / ידנית / ייבוא מאקסל + תבנית; "חזרה" from `/school/new` reopens it via `backTo` + `openAddSchoolMethod`). The whole import lives in `components/schoolImport/` — `schoolImportConfig.js` (field list, mapping layout, matchers, and the few option lists AdminPage shares), `useSchoolImport.jsx` (file → mapping → problems → send; returns `elements` + `resultCard`), `existingSchoolCompare.js` — never copy it back into a page.
- **Who may import: `can_add_school` + `can_import_schools`** (new 2026-12-25: manager on, advisor off, owner-only grant — `OWNER_ONLY_GRANT_PERMISSIONS`; `/users/me` returns it). An advisor who has it imports from the home screen (ניהול → בתי ספר stays view-only for advisors). The server enforces it on `POST /schools/import/preview` and `GET /schools/import/users` (the org's users with email/work phone for matching advisor cells — an advisor can't read `/users/all`). An advisor's new school carries its "פרטי ליווי" + advisors in `POST /schools/` `onboarding` (one request; the directory-copy path applies it too); an owner/manager's still goes through the year-admin + typed-advisor calls.
- **An existing school in the file is never updated blindly (decided 2026-12-25):** the problems window shows "עכשיו בכרטיס ↔ בקובץ" per changed field with a checkbox (default: ticked only where the card is empty), "עדכן את N הפרטים המסומנים" or "הסר את השורה" — for everyone. The preview returns per existing school `edit_mode` (`direct` — owner/manager, or an advisor with `can_edit_school_directly` who can see it; `request` — an update request of the ticked card fields, needs approval; null — locked) and `current` (card columns, the year's ליווי, typed advisors). A school the importer can't see is only `no_access` — no name, id or values (an advisor never sees the recycle bin); its row can only be removed. Year fields / advisors of an existing school: owner/manager only (an update request carries card columns only) — except `order_amount_gefen`, which an advisor in `direct` mode may tick, as on the card (decided 2026-12-27). A general note is offered unticked (a re-import would add it again) and is added, never replaces. A row with no name of an org copy is sent with the copy's own name (`SchoolIn.name` is required — 2026-12-27, 38 rows refused). A direct update that takes a contact's email off the card first asks about future meetings still inviting it (`ContactChangeMeetingsModal` with the school's name, one school at a time; "ביטול שינויים" skips that school). `POST /schools/{id}/update-requests` and a duplicate-symbol 409 of `POST /schools/` answer an advisor only about a school they can see (the request stores the card's current values; the 409 names the school).
- **The client Excel import (ניהול → בתי ספר → "ייבוא מאקסל", 2026-12-22) knows the directory:** before parsing, `POST /schools/import/preview {symbols}` (see the permission above) answers per symbol `client` / `recycle` (= a duplicate — see the comparison above) / `org_copy` (the row is sent with `use_directory_copy` → `create_school._activate_directory_copy` turns that copy into the client — never a second card, an empty cell never erases the copy's value) / `directory_only` / `not_in_directory`, plus the directory values and the contact names the org's card already has (coordinator check). The mapping window's "השלם את שאר הפרטים מהמאגר" checkbox (`ImportMappingModal directoryFill`, optional — the user still maps every column himself; nothing is guessed): a `directory_only` row takes the directory's value for every field it leaves empty (the file wins), the name stops being a mandatory mapping, and the row is sent with `fill_from_directory`. `school_directory.fill_values` = those values, never the Ministry placeholder phone (`phone_valid=false` — also in `adopt`). Updating an existing school writes only the ticked fields, never an empty cell, and only ADDS the file's advisors to `restrict_access_to`. **"גישה" (decided 2026-12-28):** a mapped column (exactly כולם / היועצים המלווים / a user's exact full name, email or work phone — no guessing; anything else is asked like an advisor name, type `access`, whose answers also offer the two words: `ACCESS_PICK_*` → `accessFromPicks`) and/or a fixed value (kind `access`: "all" | "advisors" | [ids]); nothing chosen = everyone (`null`) — it used to be only the accompanying advisors. One rule, `schoolImportConfig.accessRestriction` (nobody left = everyone, like the card). An existing school gets a never-ticked "גישה" compare row (the card's advisors + the file's for "היועצים המלווים"); ticked, it replaces the access instead of the add-only rule. An advisor may set it too. `_activate_directory_copy` writes an explicit `null`. "אמצעי הזמנה" is matched only by the card's exact words (`matchOrderMethod`; comma-separated, "אחר - text" = other + its text) — every other value is asked once per value (kind `tokens`, answered for every row with it; "אחר" keeps the value as its text). `SchoolImportProblemsModal` answers a value repeated in 2+ rows once ("ערכים שחוזרים בכמה שורות": unknown/ambiguous advisor name per column, with "also in the other advisor columns"; select fields; finance software; coordinator role) and re-derives coordinator slots when a service type / accounts are picked there (`slotsFor`). "הורד תבנית" = an empty workbook with every field's header. The manual add (`AddSchoolPage`, the admin add modal) shows `DirectorySymbolHint` for a typed symbol the directory knows → "המשך מהכרטיס שלו" (`/school/{id}?onboard=1`).
- **The school-import mapping window (`ImportMappingModal` with `layout={IMPORT_LAYOUT}`, 2026-12-22)** is a wide window of sections (פרטי בית הספר / פרטי ליווי / אנשי קשר / מתאמי פגישות / הערות) with small tables; field placement + "ערך קבוע לכל בתי הספר" (+) live in `AdminPage.jsx` `IMPORT_FIELD_EXTRAS` (`section`/`table`/`row`/`col`/`fixed: {kind: select|number|duration|users|role}`). A fixed value is used where the row's cell is empty (or no column is mapped) — order: cell → fixed → directory; it never replaces an unrecognized cell (that still goes to the problems window) and is already in the stored form (no `match()`). It counts as "mapped" for required fields. User import keeps the old compact list (no `layout`).
- **Data responsibility:** only the official file is ours. An org's own file goes through `POST /directory/org-import` into its OWN copies only (never its clients), with a recorded rights confirmation (`school_directory_imports.kind='org'`).
- Placeholder phones in the official file (`phone_valid=false`, ~200) must never be used for call matching.
- **What a school sees is its OFFICIAL name (decided 2026-12-17):** an org's `schools.name` is often an internal nickname ("614347 - 1/1 - קול אליהו" — 624 of 633 linked schools differ). Anything sent or shown to a school — task messages (`{school_name}`, via `official_name` set by `school_directory.with_official_names` and read by `tasks_router._school_facing_name`), the agent's tasks (its prompt forbids writing a name as text), booking / direct-coordination / missing-files / check-file-request emails, the Outlook event subject (`"<type> - <official name> - <symbol> - <city> - <contact> - <phone>"`, `_build_meeting_subject`) and the public `/book`, `/upload`, `/check-upload` pages — goes through `school_directory.official_names` / `official_name` (this org's link → directory name; else a symbol only this school of the org has and no other school of the org is linked to; else the org's name — districts/ownerships too; never raises). **Any new school-facing text with the school's name must use it, never `schools.name`.** Staff screens, notifications and exports keep the org's name. `tests/test_official_school_name.py`.
- **The "מאגר בתי ספר" screen (`DirectoryPage.jsx`) loads the WHOLE directory once** (`GET /directory/schools-all` → `school_directory.all_directory_items`, gzip-compressed ~0.6MB; directory rows cached per worker 10 min, cleared by `publish`) and filters / sorts / virtualizes in the browser like the home screen (shared `columnFilters` header filters, "עמודות להצגה", prefs in `profiles.client_tables_prefs.directory`). The paged `GET /directory/schools` stays for the pickers' search. `columnFilters.jsx` must stay fast at ~6,000 rows: compare text with the shared `HE_COLLATOR` (never `localeCompare(..., options)` per call — 60× slower), look selections up through `selectedSet` / a `Set` (never `array.includes` per row), and the header menu draws at most `VALUE_LIST_LIMIT` values.
- **`school_directory.district`** is NOT from the official file: filled once (2026-11-19) from an older symbol→district file (7.1.2025; 5,594 filled, ~370 without). `publish` never sends it, so a new upload keeps it — don't add it to `EXPECTED_HEADERS` / `_DIFF_FIELDS`. It is in `COPY_FIELDS` (new copies get it); the directory filter (`district`, `__none__` = none) reads the directory value, while the shown value prefers the org copy's (`COPY_SELECT`).

### Calls scan — `POST /calls/process-new-calls` (ambiguous / unknown-number call prompts)
Triggered **every 5 min by Supabase pg_cron + pg_net** (job `calls-process-new-calls`, `CRON_SECRET` read from Supabase Vault secret `cron_secret`); `.github/workflows/voicenter-poll-calls.yml` is only a backup (GitHub's schedule lagged 3-7 h — the cause of day-late "which school?" prompts). Change frequency with `cron.alter_job` — no deploy needed. Overlap-safe: per-org lease `calls_integrations.scan_lock_until`, and `calls_scan_processed (org_id, call_id)` (service_role only, deny-all RLS, rows pruned after 3 days) records calls already handled, because each scan re-pulls a 3 h lookback (providers filter by call START, but a call only appears once it ENDS) and keeps calls that ended after `last_call_scan_at − 30 min`. `calls_call_contact_resolutions` is unique on `(org_id, call_id)`. The caller advisor sees an `AmbiguousCallPopup` (feed: `GET /calls/calls/ambiguous/my-prompts`, calls from the last 48 h) in addition to the bell notification.

**A question only when there is a real choice (2026-12-17, "גוונים 675694": one number on the secretary AND the finance contact, both "עמית", asked "which school?" with that school twice — 107 of 223 prompts were like it):** `calls_router._contact_options` groups a number's contact-map matches into PEOPLE (school + whitespace-normalized name; one person's roles joined, e.g. "מנהלנ/ית, אחראי/ת כספים" — a joined label gives meeting attribution no tichon/chativa signal, so a principal of both stages is placed by time). One option → no prompt. One school with different names → "who did you talk to?" (`_ambiguous_prompt_wording`) — and the call already BELONGS to that school while asked (`school_id` set, names joined "נטלי / בת אל", `pending_contact_resolution`; `pending_school_resolution` stays false so the school tab and meeting "בפועל" count it — never hold a certain school back for a label); several schools → each school once. The row stores `candidate_contacts` (`{key, school_id, school_name, name, roles, role}`), `candidate_schools` stays de-duplicated for old tabs; `resolve-contact-school` takes an optional `contact_key` (validated against the row's `candidate_contacts`) → `resolved_contact_name/role`. Answered by school only (old tab / manual link) while that school has several names → the call shows them all ("נטלי / בת אל"). The contact map also indexes `secretary_chativa_*` / `finance_contact_chativa_*`, and every חט"ב row (principal too) only where the card shows it — six-year and not `*_same_person` — since hidden rows may hold stale values (5 schools had them). **One rule, `calls_router._visible_contact_rows`**, used by the contact map AND `schools_router._school_phone_suffixes` (a school's own EXM pull + contact-phone-change resync; `_CONTACT_PHONES_SELECT` carries `stage` + the `*_same_person` flags for it) — never list contact phone fields anywhere else. A six-year "same person" row's role names both divisions ("מנהל/ת, מנהל/ת חט"ב"), so its calls are placed in a meeting by time, never tichon-only. Frontend: `components/calls/ambiguousCallOptions.js` (popup + bell). Prevention: `components/contactPhoneDuplicates.js` + `DuplicateContactPhonesModal` before saving a card (SchoolPage, AddSchoolPage, admin modal, ClientPage) — different names on one number always, one name under several roles only when the edit created it, never a role with its own חט"ב row. `backfill_ambiguous_call_prompts.py` settled the prompts already open (and refreshed their bell copies). The popup/bell ask "who?" only when one school has 2+ people; one person per school keeps the school buttons.

**EXM rate limit + manual-link snapshots (2026-12-01, district cards with ~65 linked calls got 429 → "שגיאה בטעינת השיחות", and meetings logged for past days never got their calls):** `exm_adapter._post` retries a 429 / non-JSON answer (Retry-After or 1-2-4 s) on one pooled `httpx.Client`, then raises `ProviderBusy` (HTTP **429**, not 502 — the frontend auto-retries 502/503/504, which multiplied the load; the calls tabs show its message). `calls_call_school_links.call_time` + `call_snapshot` (the provider's call, `_link_snapshot`) are saved at link time / on first fetch (`_store_link_snapshots`) — only from the provider's own data (never a client-sent time: it decides which days a link is looked up for) and only an hour after the call ended (`_snapshot_is_final`, a recording may still be processing) — so `_pull_school_calls` asks EXM only about the contact numbers and links without a snapshot whose time is in range — never one request per linked call. A failed `_sync_school_days_calls` (school, day) goes to `calls_day_sync_retry` (service_role only, deny-all RLS) and is retried by the calls scan (`retry_failed_day_syncs`, 5 per run, 5→160 min, then given up) — never only logged.

**Manual "שייך שיחה" (`POST /calls/calls/{id}/link-school`):** owners/managers link any call (ניהול → שיחות); anyone else only their own call (אזור אישי → שיחות, `canLink`) — the body's `call_time` is required for them and the server re-pulls that day to check `advisor_id`/`handler_ids` (`_is_own_call`, same rule as `/my-calls`). Target = any card of the org (school, directory copy, district/ownership). A link that answers the call's open prompt closes it (`_close_prompt_answered_by_link`), and both this and `resolve-contact-school` recompute that day's meeting "בפועל" (`_after_manual_school_attribution`). Calls carry `linked_schools` (names) so "שם מוסד" shows manual links too.

**"הסר שיוך שיחה" — undoing a manual link (`POST /calls/calls/{id}/unlink-school {school_id, mirror_call_ids, call_time}`, 2026-12-20):** owners/managers undo any manual link of the org, anyone else only links they made (`linked_by`, `_can_undo_link`); no card access needed, so a wrong card can be fixed from אזור אישי. A certain (contact-number) match is never a link and is never offered. Back to the state before the link: the row is deleted, or set back to `excluded` when the link was made over an exclusion (`previous_state`); the "which school?" question it closed is reopened (`answered_resolution_id`; a link without it: an `unknown` question resolved to the card, or an `ambiguous` one the linker resolved within 60 s of the link — an answer given in the popup stays) unless another link of the call still answers it — the reply says what the row shows again (`pending_school_resolution` + `candidate_schools` for an ambiguous one; nothing for an unknown number, whose popup asks again — `CallRow.unlinkedCallPatch`); the card's `meeting_call_links` go and the day is re-attributed for the cards the call still belongs to AND the card itself (`_after_unlink` — the other side's record of an internal call may still be linked to it). A meeting auto-completed by the call stays completed. **Every manual link is written through `_write_manual_link`**: an existing link keeps its linker (nobody takes over a colleague's link, and with it the right to undo it). `link-school` returns `can_unlink` for the card it just linked (false when a colleague's link was already there). Who sees the option is decided server-side: `mark_school_unlinkable` (a card's tab → `unlink_call_ids`, incl. a mirror record) and `mark_unlinkable` (`/my-calls` → `linked_schools[].can_unlink`); calls carry `link_owners` + `school_from_resolution` (true only when the answer chose between SEVERAL schools — one school with several people is certain) for it. UI: `CallRow` `UnlinkCallModal` (card tab + אזור אישי "שיחות"/"ראשי"; not ניהול → שיחות).

### ניהול → "הגדרות" — org details + office phones (`routers/org_settings_router.py`, `/org-settings`, `OrgSettingsTab.jsx`)
- **Access:** owner always; a manager only with `can_view_org_settings` / `can_edit_org_settings` (default off, `OWNER_ONLY_GRANT_PERMISSIONS` — only the owner may grant them, as a role default or a per-user override; edit implies view). Advisors never.
- **A card whose symbol the directory doesn't know → one email to support (`backend/directory_missing.py`, decided 2027-01-01 — replaced the Claude research of 2026-12-31):** `create_school` and `_relink_if_symbol_changed` call `directory_missing.after_school_saved` (never raises; active `school` cards, 5–6 digit symbols; the owner's test org `גפן AI` is skipped — `DIRECTORY_MISSING_SKIP_ORG_IDS`). One row per symbol in `directory_missing_alerts` (service_role only, deny-all RLS; later orgs appended to `requested_by`, no second email). Gmail to support@gefenai.co.il: what the org entered, who/when, and the infocenter download steps. Sent on a background thread (`contextvars.copy_context`); pg_cron `directory-missing-process` (every 10 min, `POST /directory/missing/process`, X-Cron-Secret) retries; 3 attempts. Tests never send (`tests/conftest.py` `_no_live_directory_missing`; marker `real_directory_missing`).
- **Supplementing the directory from the Ministry's full institutions report (infocenter "דו\"ח נתוני מוסדות בשנה נוכחית", done with Claude in chat, first on 2027-01-01):** the owner downloads it (steps in the email / Claude's memory) into the project folder "מאגר בתי ספר". Claude compares by symbol (duplicate rows collapse; a symbol whose rows differ is shown, never chosen), shows new / existing-with-differences / identical (skipped), the principal first (a one-letter / word-order / double-surname difference is a typo, listed apart), and writes only what the owner approves — a file's empty value never clears the directory's. Nothing absent from the file is touched, and org cards never change. Mapping: "שם וסמל מוסד" → symbol + name, "סוג פיקוח" → supervision, "משכבה... עד שכבה..." → grades, "מוטב" → ownership (code + name; "בעלות" is empty there), "ימי לימוד" א..ז → sun..sat, "סוג מסגרת" → `institution_kind` (בית ספר = NULL). District: "גורם מדווח" when it is a district (תל אביב → תל-אביב, חינוך התישבותי → חינוך התיישבותי, ממלכתי חרדי → חרדי, "העיר ירושלים" its own district since 2027-01-01), else the folder's "מחוזות לפי סמלי מוסד משנת 2025.xlsx", else data.gov.il (current "SHEM_MAHUZ" / 2015 "מחוז גאוגרפי": two agreeing → filled; one → the owner decides), else empty. New rows get `origin='infocenter'`; `publish` marks only `origin='official'` rows missing and keeps a row's `institution_kind`. Back up the directory first (`backups/`). After adding rows, link unlinked active cards of their symbols (`link_school_if_in_directory`).
- **Owner-only fields, always:** `organizations.name`, `business_number`, `business_type` (`osek_patur` | `osek_murshe` | `company`, also asked at signup → `org_signup_requests.business_type`), `owner_name`, `org_email`. `owner_phone` + office phones need edit permission.
- **`organizations.org_email` is record-only:** empty = the owner's signup email is shown. Never write `owner_email` from here — it is the login email and `approve_request`'s duplicate-org key. `GET /signup/requests` overlays the org's current details on its signup row for the superadmin.
- **`org_phones`** (service_role only, deny-all RLS): `label`, `phone`, `handler_ids UUID[]`. A calls line can belong to an office phone instead of a user: `calls_agent_mappings.org_phone_id` (FK, cascade) with `advisor_id` NULL — CHECK exactly one of the two; the existing UNIQUE `(org_id, provider, agent_key)` keeps a line with one owner (`POST /calls/mappings` → 409 on an office line; `PUT /org-settings/phones/{id}/lines` → 409 on a user's line).
- **In the calls pipeline (`calls_router`):** a counterpart matching an office phone (its number, or a phone-shaped line assigned to it) is named `"{label} – {org name}"` by `_build_profile_phone_map` (kind `org_phone`, wins over users). Any profile-map match (office phone OR a colleague's work_phone/line) sets `internal_counterpart` and never raises the "unknown number" prompt (`_needs_unknown_prompt`). A call ON an office line gets `org_phone_id/org_phone_label/handler_ids`: its ambiguous/unknown prompts go to the handlers (`calls_call_contact_resolutions.org_phone_id` + `notified_recipient_ids`, fed to their popups by `_my_prompt_filter`; one answer closes it for all — `_resolution_readers`), and it shows in their "השיחות שלי". No handlers → ambiguous to owners/managers (bell), no unknown prompt; Track A never alerts an office line.

### Outlook webhook subscriptions — renewed by pg_cron twice a day
pg_cron job `calendar-renew-subscriptions` (jobid 5, created 2026-11-13; `0 4,16 * * *` UTC = 06:00/18:00 Israel in winter) calls `POST /calendar/renew-subscriptions` (same `net.http_post` + Vault `cron_secret` shape as the other jobs). It renews only subscriptions expiring within 24 h, so extra runs are harmless; a subscription Graph no longer has is recreated. `.github/workflows/renew-calendar-subscriptions.yml` stays as a backup, and it is the only one that emails on failure (pg_cron fails silently — `net._http_response` keeps responses for ~6 h only). Graph sometimes takes 15-30 s to renew one mailbox, hence `timeout=30` in `graph_client.renew_subscription`; renewals run one by one, so the workflow's `curl --max-time` is 300 s — keep it well above (subscriptions due × 30 s) or the backup emails false failures.

### Meeting "בפועל" + auto-completion — how it stays near-real-time (target: ≤5 min from call end)
- **New calls:** the scan above attributes them to same-day meetings (`_attribute_new_calls_to_meetings`, no extra provider request; a failure is retried next scan) and runs `_sweep_auto_complete_meetings` (DB-only, today + yesterday).
- **Safety net:** `.github/workflows/meeting-call-activity-recompute.yml` (measured at every 4-8 h) calls `POST /schools/meetings/recompute-call-activity`, which catches e.g. a meeting logged after its call, for today + yesterday only. There is deliberately no pg_cron job for it (decided 2026-11-06): opening the row's "בפועל" panel updates such a meeting at once, and of 136 meetings logged after their start time since 2026-10-01, none stayed `scheduled`.
- **A meeting logged for (or moved to) a day that already came** gets that day's calls in the background (2026-11-29, school 961003 — before it, only opening the row did): `create_meeting`, `update_meeting` (date changed), `reassign-school`, an Outlook move and the meeting import call `_resync_meeting_calls_after_move` / `_sync_school_days_calls` (the import: current academic year only, one pull per day). A moved meeting first drops its **automatic** links of another day/school (`_detach_other_day_links`; manual links stay) and those calls go back to their own day. **Any new path that sets or changes a meeting's date or school must do the same.** `_sync_school_days_calls` skips future days, asks EXM per school and any other provider once per day.
- **Contact phone changes** (`_resync_school_meetings_after_contact_change`): every meeting of the current academic year up to today (was 30 days); triggered by the school card, update-request approval, `save-contact`, `PUT /clients/{id}/contacts` and the two task contact paths (`tasks_router._resync_calls_if_phones_changed`).
- **Rule (`_maybe_auto_complete_meeting`):** org automation on + status `scheduled` + scheduled **start_time** passed + calls + offline ≥ 5 min + not `meetings.auto_complete_blocked`.
- **`meetings.auto_complete_blocked`:** set when a user moves a meeting from `completed` back to `scheduled` (PUT/PATCH, `_apply_auto_complete_block`), so automation never re-closes it; cleared when the meeting's date changes (including from Outlook). Manually marking it completed always works.
- **`status` is written by `PUT /meetings/{id}` only when the client sent it** (`model_fields_set`), and `MeetingRow.performSave` sends it, with `status_changed: true`, only when the user changed it. Do not restore a `"scheduled"` default or send the row's status on every autosave: a row that hasn't yet seen a server-side auto-completion would silently reopen the meeting. A PUT with `completed` → `scheduled` and no `status_changed` comes from a tab loaded before this rule, and that status is dropped.
- `actual-detail` returns `meeting_patch` so opening a row updates its columns and status at once. Under a status filter, silent polls (admin/personal) add a second unfiltered request for today + yesterday only (`recentDateBounds`), so a just-closed row keeps refreshing. Do not drop the status filter from the main poll: that returned ~1,900 rows instead of ~26, every 20 s per tab.

### `meeting_reminders` + `meeting_upload_followups` — what was emailed for a meeting (the "נשלח ל..." popover)
Both tables also hold `message_type` ('reminder' | 'upload_request' | 'upload_followup'), `recipient_role`, `subject`, `body_html`, `open_token`, `opened_at` (followups also `recipient_name`). Rows from before 2026-11-04 have these empty; `GET /schools/meetings/{id}/messages` (`MeetingMessagesPopover.jsx`, via `MeetingRow`) infers their type/role and shows "לא תועד" for the rest.
- **Follow-ups must stay out of `meeting_reminders`:** `send_due_reminders` skips any meeting with a row there for its date, so a logged follow-up would cancel the day-before send.
- **When the reminder / file request goes out (2026-12-02, school 414839 — moved to the same day after the daily run, and the GitHub cron fired at 12:30–22:41 instead of 05:00):** pg_cron `meeting-send-due-reminders` calls `POST /schools/meetings/send-due-reminders` every hour; the endpoint decides by Israel time (`_reminder_window_open`: Sun–Thu, 08:00 main send through the 16:00 run (was 20:00 until 2026-12-03); outside it returns at once with no query). Each run takes tomorrow's meetings (`_due_meeting_dates`) + today's that start ≥3 h later (`_same_day_far_enough`; no start time = never; worded "היום" by `_day_phrases`). "Already sent" = a row with the meeting's CURRENT date (`meeting_reminders.meeting_date`; a legacy NULL row counts only if sent ≤4 days before — `_reminded_for_date`), checked before loading anything else, so a quiet hourly run is two small queries and a moved meeting is reminded again for its new date. `meeting_reminder_claims` (PK meeting_id+meeting_date, service_role only, deny-all RLS — `_claim_meeting_reminder`) keeps two overlapping runs from both sending (the GitHub backup `meeting-reminders.yml` is ON HOLD since 2026-12-03 — disabled in GitHub, schedule commented out; pg_cron is the only trigger); a send ends by setting `finished_at`, and only an UNFINISHED claim older than 10 min (a run killed mid-send) is taken over — never a finished one whose rows failed to log, which would resend every hour. A reused upload link is extended to the meeting's current date + grace (`get_or_create_upload_token`), so a postponed meeting's new request never carries a link expiring before it. Status `postponed` never gets a reminder (decided 2026-12-02). The row badge (`/reminder-status`) counts only rows of the current date; the popover lists older ones as "לתאריך הקודם" (`previous_date`).
- **Open tracking (`backend/email_tracking.py`):** `add_open_pixel` returns the html to send + token; store the ORIGINAL html in `body_html`, so previewing never counts as an open. `GET /public/email-open/{token}.gif` records the first open, ignoring hits under 15 s after sending (mail scanners). Requires `BACKEND_PUBLIC_URL`; without it `open_token` is null and no opens are recorded. The UI says "נשלחה" until an open is detected, never "not opened", since a missing open proves nothing. Any new meeting email should follow the same pattern.
- **`request-missing-files` recipients** come only from `_upload_request_recipients` (logged file-request recipients, then legacy fallbacks); the optional `recipient_email` is validated against that set, so a client can never direct mail to an arbitrary address.

### Meeting file requests per division (six-year schools)
- **`meeting_upload_tokens`** has `recipient_email`, `recipient_name`, `division_scope` (JSONB; null = whole meeting). Each file-request recipient has their own link; `get_or_create_upload_token` reuses by meeting + recipient + scope. Older links have no recipient and show the whole meeting.
- **`send_due_reminders`** derives the responsibles from `stage_scope` (`_gefen_files_slots_for_meeting`), and each one's scope from the slots they hold (`recipient_division_scope`): one person on both divisions = null, one email, full list.
- **Only the performing advisors' calls enter a meeting by themselves (`backend/meeting_call_questions.py`, decided 2026-12-31):** a call of someone who performs none of the school's meetings that day (no side in `advisor_ids`) is never linked to another advisor's meeting — `split_calls` (used by `_recompute_meeting_call_activity` and `_rehome_call_links`) turns it into a `meeting_call_questions` row (service_role only, deny-all RLS; `UNIQUE(org_id, call_id, school_id)`; status pending | linked | not_related | moot) and the person on the call (the line's user, else an office line's handlers) is asked "is your call related to X's meeting?" — popup for 48 h (rides on `GET /calls/calls/ambiguous/my-prompts` → `meeting_questions`), bell `meeting_call_question` for calls of the last 7 days. `POST /schools/meetings/call-questions/{id}/answer {meeting_id|null}` (the person on the call, a performing advisor of a candidate meeting, or `_manages_others_meetings`): yes = a `manual` link, no = stays out; `apply_to_day` ("לא, וגם לא השיחות הבאות שלי עם בית הספר היום", only the person asked, only with no) closes their other waiting questions of that school-day and marks new ones of that day `not_related` with no bell/popup (`applies_to_day`, `day_answer_users`) — another day asks again, and a call of theirs in a meeting they perform still enters by itself; the "בפועל" panel lists such calls apart (`other_users_calls`, "צרף לפגישה") and lets a call attached this way be taken out (✕, confirmed). A call linked before the rule stays pinned to its meeting while it is live (`kept` — never moved by time; cancelled → a question), a "yes" whose manual link is gone (meeting deleted, call unlinked and relinked) is asked again, a live meeting with no performing advisor keeps the old fallback, and a person who joins the meeting gets the call by itself (question `moot`). Any new path that attributes calls to meetings must go through `split_calls`.
- **`build_upload_checklist(..., division_scope)`** narrows the list; **always pass the token's scope** on recipient-facing paths. Its `multi_division` flag is what keeps a one-division list from accepting another division's files, so don't derive that from the scoped `divisions`.
- **Files are one shared pool per meeting + year:** `compute_upload_comparison` counts a file for every division it serves (`file_divisions`: detected `division_type`, now also set for finance and planning files, plus `meeting_upload_files.covers_divisions`). That's how a combined file isn't requested twice. This works because `reconcile()` already filters a finance file by the report codes of the division being checked.
- **`covers_divisions`** is set only by an advisor (`PATCH .../uploaded-files/{fid}/coverage`, "השתמש בקובץ הקיים" in the popover) and only on finance files: a combined export looks single-division when the other division had no expenses. Gefen and planning files are excluded because marking them would leave that division with no data in the check. Files from earlier checks are deliberately never reused, since they'd be out of date.
- **`GET .../upload-comparison`** (notifications, school card) goes through `_meeting_upload_comparison`: once recipients have scopes it shows the union of what they were asked, not the whole-school list, which would ask a one-division meeting for the other division's files.
- A combined gefen file is still checked as one run, not split per division; a combined gefen file of a school with separate accounts (alone or with single-division files) is split per division first (see "Files → account" above), never returned as `gefen_division_ambiguous`.

### "בקשת קבצים לבדיקה" — file requests with no meeting (`routers/check_file_requests_router.py`)
- **What:** the checks tab's button (`CheckFileRequestModal.jsx`, log `CheckFileRequestsLog.jsx`). Emails school contacts that have an email (default = `gefen_files_responsible`, each with its slot's division) a personal link `/check-upload/:token` (same `MeetingUploadPage`, `kind="check"`) for the card's academic year. The sender can drop checklist items and edit the message (`TemplateBodyEditor`; `{files_list}`, `{upload_link}`, `{expires_date}` are critical and also enforced server-side).
- **Own tables, never the meeting ones:** `check_file_requests` (one row per recipient sent; `batch_id` = one send, follow-ups share it; `requested_items` = the snapshot of what was asked, since items can be dropped) and `check_request_files` (keyed by `batch_id`). service_role only, deny-all RLS. Never write `meeting_reminders` / `meeting_upload_*` from here.
- **Limit:** `MONTHLY_LIMIT` (5) recipients per school per Israel calendar month, org-wide. "בקש שוב את החסרים" counts, a failed send doesn't, and a "sending" row stops counting after 10 minutes. Reserved under `booking_locks(["filereq:{school}"])` (rows inserted as `sending` inside the lock, emails sent outside it). 429 `monthly_limit`.
- **Link:** `LINK_DAYS` (7) days, until the end of that day (Israel). A follow-up gets a new link.
- **On upload:** only `sent_by` of the token's row is notified (`check_files_arrived`, `ref_id` = batch_id). "הרץ בדיקה" = `POST /analyze/check-file-requests/{batch_id}/run-check` → `_start_uploaded_files_check` (shared with the meeting check). `_rerun.kind = "file_request"` is retried by the sweep like a meeting check.
- Shared with the meeting link: `inspect_and_store_uploads` (validation + store) and `_reclassify_gefen_budgets(..., table, key_column)`.

### Meeting tasks — a division choice per six-year school ("התאמה אישית")
- **Stored on the meeting condition** in `org_tasks.success_criteria`: `stage_scope` is the default and stays mandatory (also for schools that join a scheduled task later); `stage_scope_by_school` = `{school_id: scope}` holds exceptions only. There is no `custom` value.
- **Never read `c["stage_scope"]` of a task condition directly:** use `task_logic.effective_stage_scope(cond, school)`. It is what makes sending, contact checks and progress follow each school's own choice.
- **Coverage rule — `task_logic.stage_scope_is_covered`, shared by progress and the booking page:** a meeting counts only for the division it is marked with, `both` covers both, an unmarked (NULL) meeting counts for nothing. `both`/`separate` need both divisions covered.
- **The rule applies only where stamped:** `create_task` (`_prepare_meeting_conditions`) sets `explicit_stage_scope_only` on each new meeting condition, and `_build_meeting_ranges` copies it to each range. Tasks and links created earlier, and direct-coordination links, keep the older behavior, so a closed task can't reopen because of it. Don't remove the checks on this flag: on live data, applying the rule to everything changed the results of 7 of 41 tasks.
- **Don't add `principal_same_person` to `_fetch_schools_and_meetings`' select:** it would activate the guard in `compute_task_progress` and drop the two-row display of one-principal schools (44 of 46 today). `/tasks/preview` fetches it separately for the modal's tag.
- **What the school is told (2026-12-31):** names ("קובץ אקסל ...") and each file's one-line download hint come only from `meeting_upload_logic` (`item_guidance`, `email_lines`, `public_items`, `files_list_email_html`) — every file-request email (day-before, "חסרים קבצים", "בקשת קבצים לבדיקה") and the upload page (`components/upload/uploadGuides.js`, keyed by `guide` — keep the keys in sync). Hints are computed when shown, never stored, so a check request's saved `requested_items` gets them too.
- **Kesafim2000 = one item per known budget** (it exports one file per budget; other software one file). A file's budget is read from its "סוג תקציב" (`_kesafim_file_budgets` → `budgets`); a file whose budget is unknown (old / empty export) covers one still-open budget. **"אין הוצאות בתקציב זה"** = `upload_no_expenses` (source `meeting`|`check`, ref_id = meeting id | batch id, `item_key`; service_role only, deny-all RLS), written only by `POST /public/{meeting,check}-upload/{token}/no-expenses` (the key must be a markable item of the link's own list); every `compute_upload_comparison` caller passes `fetch_no_expenses`. A file of that budget that arrives anyway wins over the mark. **The upload page no longer offers the button (decided 2026-12-31: a budget with no expenses still downloads a file — upload it, even empty);** the table, endpoints and comparison stay, so it can return. Until a real empty Kesafim2000 export is checked, confirm `identify_file` + `_kesafim_file_budgets` accept it.
- **`separate` always means two ranges**, even for one principal; `_coordinator_problem` checks both, since sending needs both. A six-year school's range label always names its division, because the participants alone don't tell.
- **The wizard asks the question when the audience has a six-year school or the task is scheduled** (a school can join by send time). If the school list fails to load, "הבא" is blocked: the question would otherwise vanish and six-year schools would silently get one merged meeting.

### Meeting tasks — "לפי סוג שירות בכרטיס בית ספר" (`meeting_service_type = "by_service"`)
- **One task, each school its own meeting:** the condition is expanded per school by `task_logic.expand_meeting_condition` from the school's card `service_type` for the task's year (inherited from earlier years): גפן/שוטף/מחוז/תקומה → that meeting; גפן+שוטף → one `gefen_current` when the גפן and שוטף advisor lists are equal (`advisor_gefen_current_same`), otherwise per the condition's required `gefen_current_split` (`separate` = a גפן + a שוטף meeting, `combined` = one `gefen_current` with all advisors). A שוטף meeting gets no division choice.
- **`by_service` never reaches a range, a token or a meeting:** `_queue_messages_for_schools` and `_check_meeting_problems` expand first (`tasks_router._school_meeting_conditions` / `_school_meeting_requirements`), and progress expands inside `_resolve_condition` / `_meeting_condition_result` (one results column; counts summed; `resolved_types` names what the school was asked). Advisor and length always come from the card (`_prepare_meeting_conditions` forces `default`); "קבע אחר לפגישה זו בלבד" overrides still work per expanded type.
- **No service type** → blocking `missing_service_type` in the pre-check (the modal saves one to the card via `PUT year-admin-data`, then re-checks); at send such a school is skipped as `incomplete_meeting_config`. Resolution is live, so a scheduled task uses the card as it is at send time.
- **Direct coordination** has the same button, but resolves in the browser (`DirectCoordinationModal.applyCardServiceType`): it fills the range from the card, and for גפן+שוטף with different advisors asks the same question ("נפרדות" splits the range in two). No backend change there.

### "יועצים שקובעים לעצמם" — `advisor_exclusions` (`{advisor_id: ["all"] | ["gefen","current","district","takuma"]}`)
- **Where:** `organizations.advisor_exclusions` = the org default (`GET/PUT /tasks/advisor-exclusions-default`); `meeting_rounds.advisor_exclusions` and `org_tasks.advisor_exclusions` = per round / task (`AdvisorExclusionsEditor.jsx` in the round's schools step and the meeting-task wizard; a new one starts from the default, a round's task from the round). Always cleaned to the caller's org advisors (`_org_advisor_exclusions` / `rounds_router._clean_exclusions`).
- **One rule — `task_logic.apply_advisor_exclusions`:** a meeting is split into parts (גפן+שוטף = a גפן part + a שוטף part; takuma uses the גפן list); each part loses its excluded advisors; a part left with nobody is dropped (a part with nobody on the card stays, for the pre-check); what's left decides the type (one part → that type, its own card length, `also_matches_types: ["gefen_current"]` so a combined meeting still counts). Other advisors of a kept part stay (`exclude_advisor_ids`, dropped in `_build_meeting_ranges`). It runs after the "לפי סוג שירות" expansion everywhere: `_school_meeting_conditions` (send + pre-check), `task_logic.expand_for_school_detail` (progress), `meeting_rounds.school_status`.
- **Stamped, never trusted:** `_prepare_meeting_conditions` writes the task's cleaned list on every meeting condition and drops `exclude_advisor_ids`/`also_matches_types` from the body. Empty → exactly the old behavior.
- **Nothing left for a school** (`_is_self_scheduled`): it leaves the task's audience at creation/activation (`_self_scheduled_school_ids`), is listed as `self_scheduled` by the pre-check (informational), skipped at send, and is status `self_scheduled` in a round (not counted as required). `DirectCoordinationModal` is deliberately not affected.
- **Changing an existing task's list — `PATCH /tasks/{id}/advisor-exclusions`** (manager+): restamps the conditions like `_prepare_meeting_conditions` and removes from the task's links every not-yet-booked request whose advisors all book it themselves (`_drop_self_scheduled_ranges` + `booking_requests.range_is_self_scheduled`; a link left empty gets `closed_message`). The audience is unchanged (a school with nothing left counts as done). `GET /rounds/{id}` marks live tasks that lack a part the round excludes (`missing_round_exclusions` — a task excluding MORE than the round is a deliberate wizard choice, not flagged) → `RoundDashboard` "עדכן לפי הסבב" sends the union of the task's and the round's lists (never removes a task's own exclusion). Why (2026-11-23): a task created before the feature had no list, so it kept asking school 512400 for the גפן meeting of a self-scheduling advisor and reopened it when he cancelled it from Outlook. `reconcile_booked_ranges` also never reopens such a request (`_live_tokens` reads the task's current list).

### "יותר מיועץ מלווה אחד מאותו סוג" — which advisor a school-booked meeting is for
- **Rule (`task_logic.chosen_default_advisors`, aliased in tasks_router; mirrored by `DirectCoordinationModal.advisorChoiceParts`):** a "default"-advisor range's card parts (גפן+שוטף = גפן + שוטף, or one `gefen_current` part when both lists are the same people; takuma = גפן), minus `exclude_advisor_ids`. A part with 2+ advisors uses the manager's choice; with none it keeps all (the old behavior). Manual advisor / "קבע יועץ לפגישה זו בלבד" are never asked.
- **Key** = part + `@tichon`/`@chativa` for a one-division range (`advisor_choice_key`), so a six-year "separate" school is asked per division and each range gets its own advisors (`_build_meeting_ranges` resolves advisors per split scope).
- **Stored:** `org_tasks.meeting_overrides[sid]["advisor_choices"]` (cleaned to the school's card at create — `_clean_override_advisor_choices`; `PATCH .../meeting-overrides/{sid}` with `advisor_choice_key`+`advisor_ids`) and `meeting_rounds.advisor_choices[sid]` (merged on task create / PATCH, `_merge_round_advisor_choices`). The task's own wins over the round's (`_effective_advisor_choices`).
- **Pre-check `advisor_choice` (blocking while `chosen` is null):** asked for every requirement in the wizard (`ask_all_advisor_choices`), and for stored tasks only on conditions stamped `ask_advisor_choice` by `_prepare_meeting_conditions` — older tasks are never held back by it.
- **Rounds:** `meeting_rounds.school_status` builds each school's `advisor_ids` with the same rule and the round's remembered choices, and lists not-yet-chosen ones in `advisor_choice_open_ids`; `RoundDashboard.physicalReadiness` doesn't demand their field days (the task pre-check checks the chosen advisor's after the choice).
- **Asked in the round setup, before the round exists (2026-12-17):** the "יועצים" step lists the round's schools with 2+ card advisors of a part (`POST /rounds/advisor-choice-preview` → `meeting_rounds.advisor_choice_questions`, the very keys its tasks ask) with `tasks/AdvisorChoiceList.jsx`; "הבא" waits for every answer. Saved as `meeting_rounds.advisor_choices` (create / PATCH merge, `_clean_advisor_choices`; in the draft as `advisorPicks`). `physical_preview` — hence the "ימי שטח" board, "היצע מול ביקוש" (also the daily check via `round_capacity_body`) and in person/remote — counts only the chosen advisors (`meeting_rounds.chosen_part_advisors`, body `advisor_choices`). Links already sent keep their advisors.
- **The audience filter answers (2026-12-17):** a filter "יועץ מלווה [גפן/שוטף/מחוז] = X" (op eq, in EVERY "או" group) answers the question for X (`task_logic.filter_advisor_choices`; never for a hand-picked list). Priority in `_effective_advisor_choices`: the task's own > the round's > the filter's; computed live at send, shown non-blocking with `from_filter` ("לפי הסינון").
- **A send never guesses:** a condition stamped `ask_advisor_choice` whose part has 2+ card advisors and no answer (e.g. a second advisor added after creation) holds that school — skip `advisor_choice_open` (`_open_advisor_choices`), listed as `advisor_choice_held` in the send reply (single send → 409 `advisor_choice_open`). The skip note shows under an older "✓ נשלח" too (a background reminder returns no list) and is cleared once the school is queued again. The task screen opens `TaskAdvisorChoiceModal` (`GET /tasks/{id}/advisor-choice-questions` + the existing PATCH) and the school is sent again.
- **A general task's plain `{booking_link}`** (no meeting conditions) opens on the card's accompanying advisors of the type (the "אין פגישה" filter's `meeting_service_type`, else the card's service type — `_plain_link_service_type` / `_plain_link_advisors`); a school with none on the card falls back to its single advisor with access (`_plain_link_fallback` — e.g. a prospect; never a guess between several), never `advisor_schools[0]` as before. `no_card_advisor` is its own list in the send reply (`no_advisor_held`), never a "missing contact" (that would open the contact window in a loop). `/tasks/contacts/check` with `needs_booking_link` reports `advisor_choice` (blocking in `TaskContactResolutionModal`) and `no_card_advisor` (skipped at send). One advisor = the old monthly link; "כלל היועצים" = a one-range link of all of them (`multi_advisor_range_link`). "סוכן ניהול" uses the same candidates (`_card_link_candidates`, falls back to the access list when the card has none) and `resolve_task_advisor` `all_candidates`.

### "סבבי פגישות" — a folder with a goal for meeting tasks (`backend/meeting_rounds.py`, `routers/rounds_router.py`, `/rounds`)
- **`meeting_rounds`** (service_role only, deny-all RLS): name, `academic_year`, `start_date`/`end_date`, `criteria` (null = manual list), `school_ids` (snapshot — "עדכון רשימת בתי הספר" = `audience-preview` + `audience-apply`, never automatic), `excluded_school_ids`, `requirement` `{meeting_service_type (incl. by_service), gefen_current_split, count_per_school, stage_scope}`, `physical_school_ids`, `cached_*` (refreshed by the `tasks-recompute-progress` cron via `refresh_round_caches`, and on each dashboard read). Owners/managers only; every endpoint checks the round's org.
- **`org_tasks.round_id`** (FK, ON DELETE SET NULL): a task in a round is an ordinary meeting task; `create_task` and `_try_activate_scheduled_task` narrow its audience to the round's schools (`_round_member_ids`, 404 for another org's round).
- **A school's status** (`compute_round` → `school_status`): its need is one condition built from the requirement and the round's dates (`round_condition`), evaluated with the task-progress code (`task_logic._meeting_condition_result` / `_expand_for_school`), so a meeting booked any way counts. The rest comes from the round's tasks: latest message + its token (`opened`/`requested`, `request.open` = live link), skip notes (`problem`). Statuses in funnel order: done, booked, partial, opened, requested, problem, untouched (+ excluded).
- **No double requests, whatever the task's filter:** a task of the round may use any filter or selection; `_round_member_ids` narrows it to the round's schools minus those holding a live request from another of its tasks (`meeting_rounds.open_request_school_ids`), unless `include_open_requests` (stored as `org_tasks.round_include_open_requests`, so a scheduled task keeps the choice). `TaskCreateWizard` (roundContext) shows the split (will get a request / already booked / outside the round / open request + "שלח גם להם"), excludes the booked ones, and runs the pre-send check on the real recipients only; reminders go through each task's own `POST /tasks/{id}/send {only_school_ids}`. A count > 1 per school is tracked by the round; each task still asks one meeting per school ("צור משימה לפגישות שחסרות" uses `require_additional_meeting`).
- **Task sends reach only the task's own schools:** `send_task_bulk` filters `only_school_ids` by `matched_school_ids`, `send_task_single` 404s otherwise — `_queue_messages_for_schools` reads any id it gets.
- **ימי שטח — `advisor_field_days`** (`advisor_id`, `day`, unique per advisor+day; `round_id` only records where it was set; service_role only, deny-all RLS): per advisor, global. (1) A condition with `use_field_days` (set by the wizard for a round's physical task; forces `meeting_type = physical`) offers each school only the field days all its advisors share inside the windows (`tasks_router._field_day_segments` in `_build_meeting_ranges`); none → blocking `missing_field_days` in the pre-check. (2) On a field day the advisor is busy all day for every **remote** range on any link (`meeting_booking_router._field_day_blocks` via `_local_meeting_busy_blocks` / `_local_meeting_busy_by_advisor` with `remote=_is_remote(range_row)` — the same function for showing and booking). The capacity hint (`FIELD_DAY_MEETING_MINUTES`) is an estimate only. **`meeting_rounds.field_exempt_advisor_ids`** — advisors removed from field days in the round (they don't visit, e.g. the שוטף advisor of a גפן+שוטף school): `_field_day_segments(..., exempt)` uses only the visiting advisors' days (the exempt ones still attend and must be free); a meeting whose advisors are all exempt keeps its normal windows. `_check_meeting_problems` gets the task's `round_id` for this. **`meeting_rounds.physical_visitors`** `{school_id: [advisor_id]}` — who goes to each physical גפן+שוטף school with different גפן/שוטף advisors, asked at creation (`POST /rounds/physical-check` → `PhysicalVisitorsModal`); `_visiting_advisors(advisor_ids, exempt, visitors)` is the single rule: only visiting advisors' field days count, and a physical meeting with no visiting advisor is built as a **remote** range on the regular dates (`_build_meeting_ranges`, `held_remotely`). `get_round_field_days` lists each advisor only under the schools they visit.
- **Physical or remote is decided per missing meeting, not per school** (fixed 2026-11-22, after 12 schools of the December round never got their remote meeting): `school_status` returns `parts` (each meeting asked of the school with its own `advisor_ids`/`required`/`booked`/`physical`), `location_need` (`physical` when a still-missing part has a visiting advisor — `meeting_rounds.visiting_advisors`, the same rule as `tasks_router._visiting_advisors` — else `remote`; null when nothing is missing) and `needs_request` (partial/untouched with no live request). `TaskCreateWizard`'s physical/remote "mismatch" and `RoundDashboard`'s physical/remote buttons read `location_need`, so a physical school whose visiting advisor already booked goes to the remote task (asked only the missing part, via `_still_missing_conditions`). The dashboard's red line "חסרה פגישה ולא נשלחה בקשה" lists every `needs_request` school; "לפי יועץ" sums each advisor's own `parts` only. A round task whose "קובעים לעצמם" list differs from the round's offers "עדכן גם ברשימת הסבב" (`PATCH /rounds/{id}` after create).
- **"הוסף בכל זאת" — `meeting_rounds.part_additions`** `{school_id: {part: {advisor_ids, length}}}`: a meeting type the school's card doesn't have, asked in this round only (the card never changes; by_service rounds; set in the setup table's "כמה פגישות" cell → `AddPartDialog`, saved with the round / draft, cleaned by `rounds_router._clean_part_additions` — round schools, org advisors, 15–240 min). One rule — `task_logic.apply_part_additions`, run right after the card's parts in `expand_for_school_reason` and `tasks_router._school_meeting_conditions` (also for a school with no service type); the added condition carries `advisor_mode: manual` + `advisor_ids`, `duration_mode: manual`, `added_by_round` (school_status / physical_preview read its advisors from it), and keeps `school_part_exclusions` (so "not needed" removes it too). Stamped on tasks as `school_part_additions` (`_stamp_round_plan`; restamped on change by `_restamp_part_additions`; never from a request body); in `ROUND_FIELDS` / `ROUND_SETTINGS`. Its count is typed in the table like any part without a card plan.
- **"פגישה לא נדרשת בסבב" — `meeting_rounds.part_exclusions`** `{school_id: [part]}` (parts gefen/current/district/takuma): the parts of its card's meetings the round doesn't need from one school (e.g. a גפן+שוטף school that needs only its שוטף meeting this time). One rule, `task_logic.apply_part_exclusions` (one part of a גפן+שוטף left → that part), run before `apply_advisor_exclusions` in `expand_for_school_reason` (progress, round status) and `tasks_router._school_meeting_conditions(..., school_id)` (send, reminders, pre-check). **Stamped, never trusted:** `_prepare_meeting_conditions` drops `school_part_exclusions` from the body and `_stamp_round_plan` copies the round's map onto every round task's meeting conditions; the wizard's pre-check reads it from the round (`_round_part_exclusions`). Edited only through `PATCH /rounds/{id}/part-exclusions/{school_id}` ("התאמת פגישות" — `rounds/PartExclusionsModal.jsx`, from the round dashboard's school table and the wizard's list), which restamps all the round's tasks and removes from that school's live links the not-yet-booked requests for those parts — a combined request too (`_drop_self_scheduled_ranges(..., part_exclusions, school_id)`; a link left empty is closed with `NOT_NEEDED_LINK_CLOSED_MESSAGE`). A school needing none of its parts is status `not_needed`; `school_status` also returns `part_options` (the card's parts + advisors, whatever is excluded) and `excluded_parts`. A plan round's `school_plan` snapshot ignores the map (`_school_parts`), so un-excluding a part finds its numbers.
- **The round and its tasks must agree on "is it booked" (fixed 2026-11-23, schools 513036/510214):** (1) every new meeting task's conditions are stamped `count_any_meeting_type` (`_prepare_meeting_conditions`): physical/remote only says how a NEW meeting is offered, a meeting held the other way still counts (`task_logic._matching_meetings`) — like the round (no meeting_type) and the booking page (`_range_existing_meeting`). Before it, a remote round task treated a booked physical שוטף meeting as missing: progress showed ✕ forever and the send built a שוטף request the pre-send check then skipped. Unstamped (older) tasks keep their results. (2) A school's request in the round = `meeting_rounds.school_request_message`: the newest message that wasn't `skipped`, and among messages of the same instant (one per coordinator) the one sent (also the task screen's send column, `get_task`) — never "the latest by created_at" alone, which picked the skipped one at random and showed "no request sent".
- **One truth for a round and its tasks (2026-11-25, school 415372 — a meeting moved to a date of the round its task never offered read as missing in the task):** `meeting_rounds.needed_keys` = what a school still needs in the round; `school_rule` / `apply_round_rule` put it on a task's condition per school (`cond["_round"]`, never stored), and `task_logic.round_covers` makes the task count a part as done once the round doesn't need it (dates, physical/remote, "פגישה נוספת", exclusions — all of it). Used by `compute_task_progress`, `_still_missing_conditions` (sends), `_fulfilled_count…` and the booking page (`meeting_booking_router._limit_to_round` / `_round_blocking`: old links too, their dates trimmed to the round; re-read inside the booking lock). A school no longer in the round is `out_of_round`: done, outside the totals, never messaged, link closed. A closed round (`is_round_closed`) only stops sends and bookings — its tasks' progress and status stay (counting every school as out would reopen finished tasks). A send / the cron never runs without the round (`strict_round`, `_progress_for_send` → 503). Don't add a round/task rule anywhere else. **An open request** = a live link whose task asks for something the school still needs (`_needed_and_asked` → `needs_request`, `open_request_school_ids`).
- **A task never goes beyond its round, and a round change never leaves tasks behind silently (`backend/round_conflicts.py`):** creating / activating / re-listing a task outside the round's dates, type, division or "קובעים לעצמם" is refused (`task_problems`, 422 `outside_round`; a scheduled one is held). Narrower is allowed. Every write of the round's settings goes through `rounds_router._save_round`: conflicts with live tasks → 409 `round_task_conflicts`, nothing saved until each has a decision (`conflict_resolutions` `{id: align|keep}`; frontend `useRoundSave` + `RoundConflictsModal` — use it for any new round save). "keep" = `org_tasks.round_exceptions` `{school_id: {school, parts, dates, aligned, by, at}, "*": {closed, scheduled}}`, shown in both screens; meetings are never changed. Existing conflicts: `GET /rounds/{id}/conflicts`, `POST .../conflicts/resolve`, `POST .../exceptions/remove` (the dashboard's "בעיות" bar).
- **A school whose details stop answering the round's filter leaves it by itself (`backend/round_membership.py`, `meeting_rounds.auto_removed` `{sid: {state: removed|confirmed|kept, reasons, saved}}`):** checked a few seconds after any detail save (`school_activity.change_listeners`, registered in main.py — another reason every write must log) and by the 5-minute cron (`refresh_round_caches`). Field conditions only (never meetings/goals/letters/computed counts); a hand-picked round: only leaving `client_status` active. The round's + its tasks' creators get a `round_school_removed` notification and a popup (`RoundMembershipPopup`, polled `GET /rounds/membership-alerts`, by undecided and not by read); `POST /rounds/{id}/membership-decision {school_ids, keep}` puts back exactly as it was (`saved`) or confirms. Answers the filter again → returns by itself. Deleting a round first takes the schools that left it out of its tasks and closes their links.
- **A task name is unique within its round** (any status, trimmed, exact): `tasks_router._round_task_with_name` → 409 `task_name_taken` in `create_task` / `patch_task`, checked under `_round_name_lock` (booking_lock) so simultaneous saves can't both pass; `TaskCreateWizard` also blocks "הבא" and `TaskRow` the rename (`TaskNameTakenModal`). Same name in another round or outside rounds is allowed.
- **"הסר מהמשימה" — `org_tasks.excluded_school_ids`:** the wizard lists the schools a task will send to (in a round: only those that will really get a request, with what each is asked) with "הסר מהמשימה" / "החזר למשימה" (`AudienceEditList` in `TaskCreateWizard.jsx`); removed ones go as `excluded_school_ids` and also as `removed_school_ids`, which alone is stored on the task (the rest of `excluded_school_ids`, e.g. a round's already-booked schools, is a snapshot re-evaluated at activation), so a scheduled task leaves them out at activation (`_try_activate_scheduled_task`) and its pre-checks skip them (`_check_meeting_problems` / `_check_contact_problems` `excluded_school_ids`).
- **"צור משימה לסבב" (2026-12-04):** the round dashboard's tasks panel has ONE create button for every school with `needs_request` (old rounds without per-meeting marks: a remote + a physical one) → `TaskCreateWizard` with `roundContext.wholeRound`: the first step only lists what each school will be asked (`POST /tasks/round-requests-preview`) and asks the booking questions the round doesn't answer (`MeetingBookingQuestions`, shared with `ConditionGroupsEditor`); "עריכה מלאה" goes back to the regular step. The preview is `_queue_messages_for_schools(..., preview=dict)` on a not-yet-created task prepared like `create_task` — a dry run of the very send path that writes nothing and mints no link. **Any new write or link minting added to `_queue_messages_for_schools` must be skipped when `preview` is set.** A school still gets one email + link per meeting coordinator. The window's "רשימת פגישות" (`rounds/RoundRequestsTable.jsx`) edits numbers per school: fewer = this task only (`meeting_overrides[sid].request_caps` `{"MM|type": n}`, cleaned by `_clean_request_caps`, applied by `_apply_request_caps` in every send of the task — the round still counts the rest as missing); more = a change to the round (`PATCH /rounds/{id}` `school_plan`, after a confirmation), never a task-only increase.

### Preparing a round — `RoundSetupScreen.jsx` + `routers/round_setup_router.py`
- **Drafts = `meeting_round_drafts`** (service_role only, deny-all RLS), deliberately NOT `meeting_rounds` rows: nothing counts, sends from or overlaps with a draft. Every owner/manager of the org sees them; saved only on "שמירת טיוטה" (`expected_updated_at` → 409 `draft_changed`), deleted by `create_round` (`draft_id`). Any new setup field must be added to the screen's `payload` and its `saved.*` initial value, or it is lost in a draft.
- **`POST /rounds/audience-explain`**: every active school + why it doesn't answer the filter (closest "או" group; must agree with `task_logic.evaluate_tree` — `tests/test_round_setup.py`). A school added by hand to a filter = an `auto_removed` entry `state: "kept"` (`round_membership.manual_entries`, request field `manual_add_ids`), so it leaves by itself only when another detail stops answering (e.g. no longer a client).
- **גפן+שוטף choices of a round (5ב):** `requirement.gefen_current_split` (different גפן/שוטף advisors, as before), `gefen_current_same_split` (same advisor: combined | separate; missing = combined, as before) and `gefen_current_split_by_school` `{sid: combined|separate}` ("התאמה אישית", exceptions only, any גפן+שוטף school). One rule — `task_logic.expand_meeting_condition(..., school_id)`: the school's own choice wins (over the card's "נקבעות בנפרד" too); else the card's flag; else the group's default. Every caller passes `school_id` (`expand_for_school_reason`, `tasks_router._school_meeting_conditions`, `meeting_rounds.part_options`). Reaches the round's tasks only by stamping (`tasks_router._stamp_gefen_current_choices` in `_stamp_round_plan`, restamped by `rounds_router._restamp_gefen_current` when the requirement changes; popped from request bodies); the wizard's pre-check reads them from the round. UI: `tasks/GefenCurrentCustomizeModal.jsx` (like `StageScopeCustomizeModal`); `audience-explain` returns `gc_same`, `gc_separate_card`, `gc_coordinators` `{gefen, current, differ}` (⚠ when the meeting coordinators differ).
- **"התאמה אישית" of six-year schools in a round:** `requirement.stage_scope_by_school` (exceptions to `stage_scope`; cleaned by `_validate_requirement`), read through `effective_stage_scope`. `round_conflicts.fit_stage_scopes` fills it into a round's task where the task says nothing; a task's own choice beyond it is `outside_round`.
- **In person per meeting (rounds by plan, 2026-12-01):** `school_plan[sid][part].physical = ["MM"]` (🏫 per cell of the "כמה פגישות" table; always sent by the setup screen). One rule — `meeting_rounds.marked_physical(rnd, sid, parts, month)` (a combined גפן+שוטף meeting: either part; a whole-round request: never; a round without the marks: `physical_school_ids` as before), used by `_round_plan_requests` (each request stamped `use_field_days`/`meeting_type`/`round_month`), `round_requests.expected_location` and `school_status` (`marked_parts`). `physical_school_ids` of such a round is DERIVED from the marks on every save (`derived_physical_school_ids`) — never edit it directly there; `physical_visitors` is unused (each part's mark says who goes). Step 6 = "ימי שטח" (`FieldDaysStep.jsx`, round-less `POST /rounds/field-days-preview`, `POST /rounds/field-days`, `DELETE /rounds/field-days/{id}`): every month with an in-person meeting needs a field day of its advisor before "הבא". The dashboard and wizard (`marksPerMeeting`) create one task for all — no physical/remote split.
- **How many of a 🏫 month's meetings are in person (2026-12-03):** `school_plan[sid][part].physical_counts = {"MM": k}` (the − k + counter next to 🏫 in a cell with 2+ meetings; a new mark = 1; 0 removes the mark; cleaned to 1..the month's meetings in `_build_school_plan`). A 🏫 month WITHOUT a count = all its meetings (rounds saved before it). One rule — `meeting_rounds.part_physical_count` / `physical_count` (combined meeting: the higher part) / `physical_split` (minus in-person meetings already booked that month): `_round_plan_requests` sends the month's first k requests in person and the rest remote; `round_requests` judges in person/remote of a counted round per month (`_location_by_count` — a count change drops only the extra requests, latest first); the "ימי שטח" board counts only k (`count`); `capacity_for` splits demand k physical / rest remote (booked meetings by their `meeting_type`); "מה אם" `_tidy` caps the counts. Frontend: `partPhysicalCounts` / `physicalPatch` (`RoundPlanStep.jsx`) — every write of `physical` in answers goes through `physicalPatch` so counts stay explicit.
- **A combined גפן+שוטף meeting in a round by plan = ONE meeting everywhere (2026-12-09):** what both parts have in a month is combined, what one part has beyond the other is a meeting of that part alone (גפן 1 + שוטף 2 = one combined + one שוטף; גפן 1 + שוטף 0 = one גפן). One rule, `meeting_plan.combined_split` (+ `split_months`): `meeting_rounds.plan_detail` puts it on the condition as `combined_split` (also via `with_round_plan`), `task_logic.apply_combined_split` turns the combined condition into its shared / part-only conditions (each with its own months, `plan_entry`, read by `plan_request_windows`; no `also_matches_types`, so a combined meeting never counts again for an extra one) — inside `expand_for_school_reason` and in the send right after `with_round_plan`. The setup screens: `plan_preview` rows carry `combined`; the table shows one cell (`RoundPlanStep` `combinedCell`, "+ גפן/שוטף בלבד" for the extra ones); both parts always get the SAME settings (🏫/count, days, hours — read merged, written to both: `sameParts` / `withPatch`); the "ימי שטח" board and the capacity check count it once (`rounds_router._meeting_units`, part `gefen_current`, its length = both durations); "מה אם" changes both parts (`round_capacity_sim.part_entries`). Separate meetings are unchanged.
- **Field days per meeting (the "ימי שטח" board):** `school_plan[sid][part].field_days = {"MM": [dates]}` — a school books an in-person meeting ONLY on the days assigned to it (`meeting_rounds.assigned_field_days` → request `field_day_dates` → `_build_meeting_ranges`, no `round_rest` fallback). Board data: `POST /rounds/field-days-preview` (`_field_day_board`), suggestions `POST /rounds/field-days-suggest`, pure logic in `backend/field_day_plan.py`. Changing a meeting's days drops its open request (`round_requests` reason `days`). No `field_days` = any field day of its advisors (as before).
  - **Offer vs. choice + hours:** `field_day_offer` = the dates the meeting's row on the board (city / any "עמודות להצגה" grouping) offers it — display only; a row offers the union of its meetings' offers to all of them. `field_day_offer_hours` / `field_day_hours` = `{"MM": {date: ["HH:MM","HH:MM"]}}` — the row's hours and the school's own (cut to the row's by `meeting_rounds.clean_field_day_hours`). Booking: `meeting_rounds.assigned_field_day_hours` (own, else row) → request `field_day_hours` → `start_time`/`end_time` on the one-day segment → `meeting_booking_router._day_hours`, applied to freebusy (both paths) AND to `_book_range_slot`. A segment without hours = the whole working day. Changing hours drops the open request (reason `days`). `advisor_field_days.source = 'row'` = a day added for a row (or a suggestion): ✕ on it in the last row offering it deletes the field day itself; NULL = a general day of the advisor, never deleted that way. `field_day_plan.validate` flags `short_hours` (every usable day's hours shorter than the meeting).
- **"הצעות לחיסכון בנסיעות" on the "ימי שטח" board — `field_day_plan.smart_suggestions`** (returned by `_field_day_board` as `suggestions`; only ever suggested): a later month's in-person meeting of an advisor, alone in its city that month, offered to an earlier field day of that advisor in that city that still has room (day hours − meetings on it − travel); every advisor of the meeting must be out that day; by city name only. "להקדים" = `RoundSetupScreen.moveMeeting` (one meeting from → to in the table's answers, 🏫 on, the day assigned + offered) — saved with the round like any table change; "לא עכשיו" = localStorage only.
- **"זמן נסיעה" between meetings on a field day — `advisor_field_days.travel_minutes`** (per advisor + day; NULL = none, no default; set from a row date's hover on the "ימי שטח" board → `TravelDialog`, `PATCH /rounds/field-days/{id}/travel`, 0–180). For an in-person request (`remote=False`) the advisor's other scheduled meetings that day are widened by it on both sides (`meeting_booking_router._travel_by_advisor_day` / `_padded`, inside `_local_meeting_busy_blocks` / `_by_advisor` — a shared meeting takes the largest of its advisors'), so showing and booking agree, live, for links already sent too. "שעות ליועצים" adds `gaps × average travel` to a physical line's demand (`travel_min`; gaps = meetings − field days).
- **Deleting an advisor field day (`backend/field_day_links.py`):** a sent physical request keeps its days inside the link (`date_ranges[].segments`), so deleting the day alone would keep offering it. Both delete endpoints (`/rounds/field-days/{id}`, `/rounds/{rid}/field-days/{id}`) go through `rounds_router._delete_field_day`: links of the org that still offer the day (not booked, physical, that advisor, a one-day segment) → 409 `field_day_in_links` with the list unless `confirm_links=true`; then the day leaves those links, and a request left with no day is removed like `round_requests.drop` (`dropped_keys`, empty link closed). `GET /rounds/field-days/{id}/impact` lists them. Every UI delete goes through `rounds/FieldDayDeleteDialog.jsx` (also the board's automatic row-day delete, on a 409). Any new way to delete field days must do the same.
- **Working hours — `organizations.work_hours` (`backend/work_hours.py`):** `{days: {"0": ["08:00","16:00"], …}, advisors: {id: {...}}}` ("0" = Sunday; a missing day = off; an advisor's override replaces the org week for them; NULL = Sun–Thu 08:00–16:00, exactly as before). Edited in ניהול → הגדרות and from the round's "תאריכים חסומים ושעות עבודה" step (`components/workHours/WorkHoursPanel.jsx`; `GET/PUT /org-settings/work-hours`, PUT needs `can_edit_org_settings`; advisor ids cleaned to the org). Applied to **every** booking link: new links get `link_window` as `scheduling_window` (`booking_token_logic.create_direct_booking_token`, the `{booking_link}` helper), and on the booking page each advisor's time outside their hours is busy (`meeting_booking_router._off_hours_by_advisor`, merged into `_local_meeting_busy_*` when `org_id` is passed — every booking path passes the token's org). Any new booking path must pass `org_id` too. The capacity step uses each advisor's week.
- **"פרטים טכניים" (in the setup's first step, under the dates — every round; merged 2026-12-03, steps are now name → schools → need → advisors → …):** `rounds/RoundBlockedHoursStep.jsx` — the org's blocked dates inside the round's dates (`POST /rounds/blocked-dates-preview`; with no school ids its `school_fields` come from all active org schools, for the add form; add/delete via `/schools/blocked-dates`) + `WorkHoursPanel`; "הבא" needs "בדקתי…" (`workConfirm`). How many of the round's schools each date blocks is shown in the summary step (the same endpoint with the round's schools). "יומני היועצים" (`CalendarSection`, exported from the same file) is in the "יועצים" step: "are the advisors' calendars surely up to date?" (`calendar.answer` yes/unsure, required for a new round); when unsure, an OPTIONAL "סמן כבוצע" person task to the round schools' card advisors (`POST /person-tasks/`, users mode, checkbox; `calendar.taskId` in the draft, so never twice); the capacity step shows per advisor whether it was marked done. Drafts carry `stepsV: 2`; an older draft's saved step ≥3 opens one step earlier.
- **"היצע מול ביקוש" step (rounds by plan, after "ימי שטח"):** `POST /rounds/capacity-preview` (nothing saved) → `backend/round_capacity.py` (pure). Per advisor × month: remote demand (round + advisors who book their own, from their card plan + other open requests via `pending_booking_demand` minus `requests_already_filled`) vs free Outlook time on working days (`DIRECT_BOOKING_*` — no org working-hours setting exists yet), minus org-wide blocked dates, our meetings and field days, counting only gaps a meeting fits in; in-person demand vs field-day hours (row hours, else "יום שטח = X"). A calendar not read = `unknown`, never free. `short`/`unknown` need "ידוע לי" (`capacityAcks` in the draft) before creating. After sending (stage 3ב-1, `backend/round_capacity_daily.py`): every active round by plan is re-checked Sun–Thu 07:00–08:00 inside the 5-minute `tasks-recompute-progress` cron (≤3 rounds a tick; claimed by a conditional update of `meeting_rounds.capacity_checked_at`), the same calculation (`rounds_router.capacity_for` + `round_capacity_body(rnd)` — the round's own open requests are its demand, never "other"), stored in `capacity_snapshot`; `capacity_alerted` = what was last told — a `round_capacity_alert` bell notification (pref `notify_round_capacity`, to the round's creator, else owners/managers) only when a line gets worse into risk/short; "unknown" changes nothing. Dashboard: "שעות ליועצים" (`rounds/RoundCapacitySection.jsx`, `GET /rounds/{id}/capacity`, `POST /rounds/{id}/capacity/refresh`) + a red line on a shortage. **Send hold (3ב-2א):** a round-plan request (`round_month`) whose advisor has a `short` line (`"advisor|MM|remote|physical"`) in the last check is not emailed — one rule, `round_capacity_daily.short_keys(rnd)` (snapshot minus `meeting_rounds.capacity_overrides` `{key: {by, by_name, at}}`; `unknown` / no check never holds) + `blocked_range(range, short)`. Enforced in `_queue_messages_for_schools` (skip note `capacity_short`, returned as `capacity_held`; a school with other, non-held requests waits too unless the send sets `capacity_mode: "send_rest"`; a single send → 409 `capacity_short`) and again in `_send_queued_row` (`_held_for_capacity`). Links already sent stay open. Pre-check kind `capacity_short` is informational only (`school_short_lines`). "לאפשר שליחה בכל זאת" = `POST /rounds/{id}/capacity/override {key, allow}` (manager); it allows ONE shortage — each check drops an override whose line is no longer short/unknown (`kept_overrides`), so a later shortage holds again. A held school has no message: `school_status.held_task_id` (from its skip note) lets the dashboard send it again ("שלח להם עכשיו"). **"למה?" (3ב-2ב, `backend/round_capacity_why.py`, pure):** the daily check runs `capacity_for(..., with_details=True)` (free minutes per day, the month's events — a private/confidential event (`graph_client.get_freebusy` `private`) never keeps its title, our meetings named by school via `calendar_event_index` — blocked dates, field days, week, demand, booked meetings); `round_capacity_daily.apply_why` keeps per line a baseline in `meeting_rounds.capacity_baseline` = the details of the last check in which the line was ok (never "yesterday" — a same-day "לבדוק עכשיו" keeps the answer), and puts `why` (the diff) on risk/short rows of the snapshot; `details` never reach the snapshot. The bell text carries only `main_reason` (no titles). `purge_ended` clears baseline + `why` of ended/closed rounds. Round list/detail endpoints strip `capacity_snapshot`/`capacity_baseline` (`_without_capacity_data`) — read only via `GET /rounds/{id}/capacity`. UI: `rounds/CapacityWhy.jsx`. **"מה אם" (3ב-3א, `backend/round_capacity_sim.py`):** `POST /rounds/{id}/capacity/simulate {advisor_id, month, changes}` (manager, writes NOTHING) — `clean` validates the changes (move_advisor / length / move_month / to_remote / add_field_day / ignore_event; only the round's schools, the org's advisors, open months of the round) into `capacity_for(sim=..., only_advisors=..., outlook_cache=...)`, run before and after with one Outlook read per advisor; `options` = the line's meetings (`contributions`), events (a private one without title), advisors + access (`advisors_with_access`, the same rule as `_advisor_has_access_to_school_row`). UI `rounds/CapacitySimulator.jsx` ("לנסות פתרון" in "שעות ליועצים"; the list is kept in localStorage only). **"להחיל" (3ב-3ב):** `school_plan[sid][part].advisor_swap` `{from: to}` and `.lengths` `{"MM": minutes}` = this round's own advisor / meeting length (the card never changes; kept through `_build_school_plan`, cleaned by `_clean_round_override`). **Every place that works out a round's advisors or length MUST go through `meeting_rounds.plan_advisors` / `plan_length`**: `capacity_for`, `school_status` (`round_advisors_on_row`), the field-day board, and sending (`_round_plan_requests` → request `advisor_swap` + `duration_mode: manual`, applied in `_build_meeting_ranges`). "מה אם" writes the same fields into a copy of the plan (so the simulation is exactly what applying does). `POST /rounds/{id}/capacity/apply` (confirm=false → what will happen; confirm=true → does it; 409 `simulation_changed` when the result or the requests to remove differ from what the page showed; `grant_access` adds `advisor_schools`): saves through `_save_round` (requests whose month / in person changed are removed like any round edit), open links follow a new advisor / length IN PLACE (`round_link_update.py`, under the requests' booking locks; booked requests never touched), notifies both advisors (`round_meeting_reassigned`), and re-runs the check. An ignored calendar event is never applied. A `reset` change goes back to the card ("לחזור לכרטיס" on the dashboard).
- Must be registered in `main.py` before `rounds_router` (its `GET /{round_id}` would take `/drafts`). Leave-page question: `guardRef` = AdminPage's `settingsGuardRef` (one `useBlocker`).
- `_fetch_schools_and_meetings(details_only / meetings_from)`: the meetings query is half of a whole-org fetch; use these when meetings aren't needed.

### The round rules its tasks — HARD RULE (`backend/round_requests.py`, 2026-11-25)
- **Every setting of a round applies at once to its tasks; a task lives inside its round.** Most is live (`needed_keys`); what isn't (divisions, in person/remote, fewer meetings) is removed from the links when the round is saved: conflict kind `requests` → window (approve / go back) → `round_requests.drop` (`meeting_booking_tokens.dropped_keys` makes the round show "חסרה פגישה ולא נשלחה בקשה"), `follow_stage_scopes` restamps the tasks. The "keep as an exception" choice was removed (`DECISIONS = ("align",)`); old exceptions hold until cancelled. Booked meetings are never touched and no email is sent.
- **Adding a setting to a round:** handle the live tasks, save it through `rounds_router._save_round` (+ `round_conflicts.ROUND_FIELDS`), and describe it in `ROUND_SETTINGS` — `tests/test_round_requests.py` fails otherwise.

### Task messages with formatting — `message_config.body_html`
- **Editor:** `TemplateBodyEditor.jsx` = `RichNoteEditor` (the meeting notes' editor, with `enableMentions={false}`, resizable from its bottom grip) + placeholder tags (`tasks/templateTag.js`). The last copy of a critical tag (`booking_link`/`meetings_list`) is protected by a ProseMirror `filterTransaction` (an extra copy can be deleted); loading content must set the `ALLOW_TAG_REMOVAL` meta.
- **Two fields, always both:** `body_template` (plain, `{key}` tokens — WhatsApp, `needs_booking_link`, the agent, old tasks) and optional `body_html` (same body with formatting, tokens as literal `{key}` text). Also on `org_task_message_templates.body_html`. Sanitized on input by a pydantic validator → `rich_html.sanitize_rich_html` (shared with meeting notes).
- **Send:** email channels with `body_html` go through `_rich_body_to_email_html` + `_email_shell` (inline styles from `_RICH_EMAIL_STYLES` — email clients ignore stylesheets; task lists → ☐/☑); without it, the old `_wrap_email_html` path byte for byte. If `body_html` lacks a link/list token that `body_template` has, the plain body is used. The editor's look (`.rich-note-email` in `index.css`) mirrors `_RICH_EMAIL_STYLES` — change both together.

### Task sends — large sends run in the background (2026-11-12 incident)
A 472-school create sent every email inside the request (~2 min) → the browser's 45 s timeout showed "failed" and the manager created the task twice; Resend's free plan (100/day) then failed the rest.
- **More than `INLINE_SEND_MAX_SCHOOLS` (20) schools** (create, `POST /{id}/send`, scheduled activation): `_send_in_background` builds the rows as `pending` (`_queue_messages_for_schools(send_now=False)`) on a thread, then `_drain_task_messages` sends them one by one (claimed, ≥0.55 s apart). `process_message_queue` is the backstop for anything left (worker killed, stale `sending`). Small sends stay inline as before.
- **Resend quota:** `email_resend.ResendQuotaExceeded` (429 `*_quota_exceeded`) → the row stays `pending` with `QUOTA_PENDING_NOTE` and the run stops sending email; a rate-limit 429 is retried. Never mark a quota refusal `failed`.
- **One send path per row:** `_send_queued_row` (shared by the queue and the drain).
- **"שלח שוב לנכשלים"** (`POST /tasks/{id}/retry-failed`): re-sends the failed rows themselves (same recipient + link), latest per recipient, never to a recipient another message of the task reached, never to a school already done.
- **No second bulk send while one runs:** `send_task_bulk` returns 409 `send_in_progress` while the task has due `pending`/`sending` rows created in the last 15 min (`_send_in_running`); rows are inserted in chunks of 25 as built, so this shows within seconds.
- **`org_tasks.client_request_id`** (unique per org): the wizard sends one per opening; a repeated create returns the existing task.

### Scheduled tasks — activated by pg_cron (2026-12-12)
A task created with a future `scheduled_for` is started by `POST /tasks/process-scheduled-tasks` (→ `_try_activate_scheduled_task`). Trigger: pg_cron job `tasks-process-scheduled-tasks` (jobid 8, every 5 min, same `net.http_post` + Vault `cron_secret` shape). `.github/workflows/task-scheduled-tasks.yml` was **disabled in GitHub** (it ran every 15 min and measured 6–50 min late). Do NOT re-enable it as a backup while both could run: activation takes no claim (the update to `active` has no `status='scheduled'` condition), so two overlapping runs could send the same requests twice — add a claim/lease first. Scheduled person tasks (`/person-tasks/recompute-all`) are still GitHub-only (every 30 min).

### "משימות על אנשי הארגון" — editing who a task is on (`routers/person_tasks_router.py`, 2026-12-29)
- **"ערוך משימה" (creator only, + `admin_tasks_manage`) = one `PATCH /person-tasks/{id}`:** the four details as before, plus optional `user_ids` (users mode: the final list), `schools` `{school_id: [advisors that stay]}` (schools mode: a school left out / empty is removed; an advisor can only be removed — a school's advisor comes from its card) and `add_school_ids` + `resolved_school_assignees` (routed like at creation via `_build_check_rows(..., manual_school_ids)`; 409 `routing_problems` while a "missing" / "no service type" / unchosen "multiple" remains; preview `POST /person-tasks/{id}/schools/check`). A request without them behaves exactly as before.
- **Removing a target someone worked on** (completed — except a field-kind completion, which is the school's data — a value, a file or a note) → 409 `removes_progress` with the list; `confirm_remove_progress: true` + `confirmed_target_ids` (the warning's targets — work done since on another target is asked about again) deletes it (and its file in `check-files`). Nothing is written before every check passes. Under `booking_locks(["ptask:{id}"])`.
- **Notifications:** added → `person_task_assigned`; no longer on any target → `person_task_removed`; staying → `person_task_updated` only for detail changes. A scheduled task's edit only changes `target_user_ids` (schools mode: nothing to edit before activation) and notifies nobody — activation does.
- **A scheduled users-mode task activates from `target_user_ids`** (`_activate_scheduled_users_task`, current org members only) — it used to run the empty school filter and go active with no targets. Activation (both modes) runs under the same `ptask:` lock on a fresh read and claims the task (`_claim_activation`: scheduled → active only while scheduled) before writing targets — never twice.
- UI: `PersonTaskEditModal.jsx` (metric shown read-only), the user list shared with the wizard (`PersonTaskUserPicker.jsx`), `SchoolMultiPickerModal` for added schools. Tests: `tests/test_person_task_assignees.py`.

### Task status and progress — refreshed every 5 minutes, nobody has to open anything
`GET /tasks/` only reads stored columns (`status`, `cached_*`). They are kept current by pg_cron job `tasks-recompute-progress` (every 5 minutes, `POST /tasks/recompute-progress`, `CRON_SECRET` from Vault; `.github/workflows/task-progress-recompute.yml` is only a backup), and `AdminSchoolTasksTab` re-reads the list every 60 s while visible, so a change shows within about 6 minutes.
- **Why every 5 minutes:** each run transfers data from Supabase, about 30 KB today and about 750 KB once a task covers all 598 schools of a large org. This frequency keeps that far below the Pro plan's 250 GB egress, so raise it only after re-checking the usage page.
- **Why a schedule, not hooks:** about 30 code paths write `meetings`, plus schools, goals and control letters. New paths need nothing added.
- **`refresh_task_progress_for_org`:** one data fetch per org + year, narrowed to the schools its tasks cover (a full fetch took 6 s for a 598-school org), and writes only what changed. A failed token lookup skips the org instead of treating tokens as none, which would reopen closed "פגישה נוספת" tasks.
- **The pg_cron job was created by hand** (2026-11-07, jobid 2) with `cron.schedule('tasks-recompute-progress', '*/5 * * * *', ...)`, same `net.http_post` shape as `calls-process-new-calls`. Check `cron.job` before relying on it.
- **Runs are sequential and have no overlap guard:** about 3 s today. If a run nears 5 minutes as orgs grow, add a lease like `calls_integrations.scan_lock_until`.

### Public booking links — no overlapping bookings, even at the same instant (`backend/booking_lock.py`)
`_book_range_slot` and `book_meeting_slot` used to be check-then-insert with no lock and `meetings` has no DB constraint, so two schools confirming the same advisor's time on different workers could both succeed (reproduced in `tests/test_booking_concurrency.py` with the protection off). Two layers now:
- **`booking_locks(keys)`** — table `booking_slot_locks` (`lock_key` PK; service_role only, deny-all RLS; same mechanism as `graph_client.calendar_sync_lock`), keys `adv:{advisor_id}:{date}` per advisor + `range:{token_id}:{range_key}` (double clicks), taken in sorted order, stale after 30 s, 503 after 15 s of waiting. Outlook is read **before** the lock; inside it everything another booking may have changed is re-read (token's `booked_ranges`/`booked_months`, `meetings` of the day, existing-meeting check, slot_policy) and then insert + `booked_*` update. Activity log + Outlook sync run after release.
- **`keep_or_discard_booking`** right after the insert: an overlapping scheduled meeting of the same advisor created earlier (`created_at`, then `id`) wins and the new row is deleted (409). Holds even if a lock was stolen.
- Any new public (school-side) booking path MUST use both. Staff-created meetings are deliberately not locked (an advisor may double-book on purpose), but an earlier staff meeting always beats a link booking.

### Booking requests and the meetings that fill them (`backend/booking_requests.py`)
A "request" = one range of a live booking link (a task's or a direct-coordination one).
- **`meeting_request_resolutions`** (service_role only, deny-all RLS; `UNIQUE(meeting_id, token_id, range_key)`, cascades with the meeting): the staff's answer to "מחליפה או נוספת?". `create_meeting`/`update_meeting` return `open_booking_requests` (open requests of the school whose dates include a staff-made, dated, live meeting, not yet answered for it); `MeetingRow` opens `BookingRequestResolutionModal` on every surface → `POST /schools/{sid}/meetings/{mid}/booking-request-resolutions`, logged as `request_resolved`. "replaces" closes the request (`booked_ranges`) and counts the meeting for that task's condition of the request's type (any meeting type, also under "בקש לקבוע פגישה נוספת", in the request's division — `task_logic._matching_meetings` via `request_resolutions` attached in `_fetch_schools_and_meetings`); "additional" keeps it open and the meeting never counts for it (nor blocks the link — `_range_existing_meeting`). No answer = the automatic rule exactly as before.
- **`meetings.booking_range_key`**: which request a link booking filled. **`reconcile_booked_ranges`** runs in the `tasks-recompute-progress` cron (every 5 min, every org with live links): a request whose KNOWN filler (link booking / "replaces") is no longer scheduled/completed reopens while its dates aren't over (`request_reopened` logged); a request with no known filler (links booked before this existed) is never reopened by guess. Deleting a meeting reopens its requests in `delete_meeting` (`requests_filled_by_meeting` before the delete → `reopen_for_deleted_meeting`), as does changing an answer from "replaces" to "additional".
- **"אוטומטי" in יומן יעיל** (`min_free_window_minutes = -1`): per advisor and day, X = the longest still-open request of that advisor covering the day (SQL `pending_booking_demand`, EXECUTE service_role only; active tasks + direct coordination; filled requests dropped via `requests_already_filled`; the school's own request excluded), else the meeting's own length.

### "יומן יעיל" — which times a public booking link offers (`backend/slot_policy.py`)
A range created with the two required questions (`min_free_window_minutes` X, 0 = no limit; `start_grid_minutes` 30/60) goes through `slot_policy`; a range without `min_free_window_minutes` keeps the original earliest-slot code path (`meeting_booking_router._uses_slot_policy`), so links already sent never change.
- **Rule:** per advisor and day (working-day edges count as events), a free gap of G minutes is worth ⌊G/X⌋ windows; only the times of minimal cost that day are allowed — first fewest windows lost, then fewest minutes of "locked" gaps shorter than X. Each advisor's calendar is checked separately (`_busy_by_advisor`), never their union.
- **Every range booking (any link) is checked to be on a date of the range, of the range's exact length and inside the working hours** before the lock; slot_policy ranges are additionally checked against the rule.
- **The same function decides what is shown and what is accepted:** `_book_range_slot` re-runs `slot_policy.is_allowed` on the live calendars (plus duration and date), since the endpoint is public. Any new booking path for such ranges must do the same.
- `requested_days` (the school's "אפשרויות נוספות" hours) is added next to the regular `days`, never replacing them.
- **Past days/hours are never offered or accepted** (all booking paths, old links included): `_upcoming_dates` drops past days, and on today's date the elapsed time (rounded up to the start grid) counts as busy (`_with_elapsed_time`); the booking endpoints reject a start time already gone.

### "תוכנית פגישות" — `school_year_admin_data.meeting_plan` (`backend/meeting_plan.py`)
- `{gefen|current|district: {"MM": count}, physical: {type: ["MM"]}}` — how many meetings in each month of the academic year, per service type; `physical` = months where one of the type's meetings must be in person (🏫 in the editor). **`physical` is information only**: a round may use it to pre-mark in-person schools for the manager to confirm — never to book or force a physical meeting (those are offered only on advisor field days). Per year, no inheritance (like `meeting_allocation_*`); manager+ only. Cleaned by `meeting_plan.normalize_plan` (model validator + the bulk endpoint) — never store an uncleaned value. Mirrored by `frontend/src/constants/meetingPlan.js` — keep in sync (`spread`/`spreadPlan` must agree: 12 = every month, 6 = every second month, 4 = first month of each quarter Sep/Dec/Mar/Jun).
- **`gefen_current_separate: true`** ("פגישות גפן ושוטף נקבעות בנפרד", kept only when true): a גפן+שוטף school is asked for a גפן + a שוטף meeting even when one advisor does both, whatever a task's `gefen_current_split` (each also counts a combined meeting held anyway). One rule — `task_logic.expand_meeting_condition(..., separate)` fed by `task_logic.gefen_current_separate(year_row)` / `tasks_router._separate_meeting_school_ids`; mirrored by `DirectCoordinationModal.applyCardServiceType`. Asked by `GefenCurrentCoordinatorsPrompt` when a save gives such a school different גפן/שוטף coordinators.
- Edited only through `components/meetingPlan/MeetingPlanModal.jsx` (school card, admin modal, AddSchoolPage, admin grid incl. bulk — a bulk edit replaces only the types changed; "לפי ההקצאה של כל בית ספר" spreads each school's own allocation). The allocation is a suggestion + a mismatch warning, never enforced.
- **Rounds "לפי תוכנית" (`meeting_rounds.plan_mode = 'plan'`, NULL = the old fixed `count_per_school`):** `meeting_rounds.school_plan = {sid: {part: {planned_before, planned_in, months, offer, manual, source}}}` — a snapshot of the card plan for the round's dates (`months` = {"MM": n} per month of the round, set in the setup table by month; when present it wins: planned_in = their sum and each request gets its month's window, `in_round_windows`; rounds without it work as before) (parts: gefen/current/district/takuma; takuma never has a plan → always typed in). What a school already has is read **live** (`meeting_plan.meetings_before`: scheduled+completed of the year before the round; a gefen_current meeting counts for both parts), so a cancelled meeting is missing again at once. Need per part = `planned_in + (carried if offer)` (`part_need`; `offer` defaults to **false**): a missed or surplus meeting is only shown to the manager, never added or subtracted by itself. Each school's count reaches the progress code as `required_count_by_type` on the condition (`meeting_rounds.plan_detail` → `task_logic._required_count_for_condition`; 0 → status `not_needed`). A school with no numbers for a part = `missing_plan` (counts nothing; create returns 422). A card change after the snapshot shows "הכרטיס השתנה" (`plan_source`) → `POST /rounds/{id}/plan-refresh`. Every round write that changes dates/type/schools rebuilds `school_plan` (`rounds_router._build_school_plan`). **Tasks of such a round:** `create_task` stamps `round_plan` on their meeting conditions (`_stamp_round_plan`, also turns off "בקש פגישה נוספת" — the plan already counts). Progress: `task_logic.plan_round_for_task` + `meeting_rounds.with_round_plan` (each school's own count). Send: `_round_plan_requests` turns each condition into one request per still-missing meeting, each with its window (`meeting_plan.request_windows`: the plan's month, whole round for a missed one; a school with no numbers gets nothing). Such a range carries `round_plan_request` + `round_id`: the booking page keeps it open **while the school still needs a meeting of its type in the round** (`meeting_booking_router._round_plan_block` → `meeting_rounds.remaining_need`, live) — never by "any meeting in its dates" (several requests of one type overlap); `booking_requests.requests_already_filled` skips it too. Plan: `C:\Users\User\.claude\plans\nifty-puzzling-tower.md`.

### "משתתפים קבועים" — the school's fixed participants per meeting type (`backend/meeting_participants.py`, 2026-12-25)
- **Stored in the work plan:** `meeting_plan.participants = {gefen|current|district: ["principal"|"secretary"|"finance_contact"|"meeting_coordinator", {extra: i, name}]}`, kept by `normalize_plan` even when `{}` (= the year's own answer: none). **Unlike the plan's months it carries forward:** a year whose plan has no `participants` key uses the latest earlier year's (`effective_for_schools`; `GET .../year-admin-data` and the admin list return it as `meeting_participants_effective` / `_from_year`). An extra contact is matched by NAME when its index moved, never guessed when gone. גפן+שוטף = both types' union, תקומה = גפן (`roles_for`). Not in `plan_source`, so it never raises "הכרטיס השתנה" in a round. Mirrored by `frontend/src/constants/meetingParticipants.js`.
- **Edited** in `MeetingPlanModal` (a chip row at the top of each type; `school` prop = the card's contacts; written only when touched — `participants:<type>` in a bulk edit's touchedTypes, and `applyMeetingPlanBulk` keeps the school's other types incl. inherited ones).
- **Booking links:** a meeting condition's `participant_source` — `"card"` = each school's fixed participants of the meeting's type, `participant_roles` = "עדיפות 2" for a school with none (required, `_prepare_meeting_conditions`); missing/`"roles"` = the old behavior exactly. **One rule: `tasks_router._effective_participant_roles`**, used by `_build_meeting_ranges` (send, reminders, rounds, the round preview) and `_check_meeting_problems` (which also returns `participants_fallback` / `participants_from_card` and per school `card_participant_missing` — all informational). Extra contacts become `extra_<i>` participants with their `role_label`.
- **Six-year contacts:** `schoolContacts.js buildSchoolContacts` offers each role's חט"ב row (`principal_chativa`, `secretary_chativa`, `finance_contact_chativa`) exactly when the card shows it (`hasChativaRow` = not marked same person, like `_visible_contact_rows` / `_role_slots_for_school`), so a pick in a meeting row / direct coordination / pre-marking is who a link of that role invites. A card-mode range whose card participants resolve to nobody at send falls back to "עדיפות 2" (`_build_meeting_ranges`).
- **Pre-marking (UI only):** direct coordination (`DirectCoordinationModal`, until the manager picks by hand) and a new staff meeting on all three surfaces (`newMeeting.js withCardParticipants` — only at creation, by the default type; changing the type later doesn't re-fill). `GET /schools/{id}/meeting-participants` returns the effective value.

### "מה נחשב פגישה בתוכנית העבודה" — what counts as a meeting (`backend/meeting_rules.py`)
- **"רק לפי תוכנית העבודה" (2026-12-09, the round setup's first question, preselected for a new round):** `meeting_rounds.meeting_rules = {"plan_only": true, "rule": null, "override": true}` — the round asks exactly the work plan's meetings for its dates: `meeting_rules.rule_for` returns `PLAN_ONLY_RULE` (nothing missing/extra from before, no questions, whatever the school's or org's rule) and `counts_in_round` counts any scheduled/completed meeting inside its dates. No org rule needed.
- Rule `{count_by: all|min|time, min_minutes, min_by_part, length_by: planned|actual, long_meeting: cap|time, past_status: {scheduled|postponed|cancelled|cancelled_reviewed|other: count|skip|ask}, show_past}`; closest wins: `meeting_rounds.meeting_rules` `{rule, override}` (snapshot at creation) > `meeting_plan.rules` of the school's year row > `organizations.meeting_plan_rules` (ניהול → הגדרות, `can_edit_org_settings`). No defaults: an unanswered question is rejected. **NULL on a round = every meeting counts** (all rounds before it) — never backfill it.
- **Questions only before a round is created** (`plan-preview` → `meeting_rules.check` / `held_stats`; includes the year's cancelled/postponed/other meetings, `_check_meetings`). Creation fixes everything: answers + `auto_decisions` in `counted_meetings` (`true` | `false` | `"not_held"` = until marked completed), and what's missing in `school_plan[sid][part].carried`. After creation nobody is asked and nothing is recomputed from the past.
- In the round: `round_counting` → `cond["counting"]`, enforced once in `task_logic._matching_meetings` (`counts_in_round`: planned OR measured long enough; link-booked always); `apply_round_rule` / `with_round_plan` pass it to its tasks, `_range_existing_meeting` to the booking page. Any new code deciding "does a round still need a meeting" must go through these. Applies to fixed-count rounds too.
- Mirrored by `frontend/src/constants/meetingRules.js`; UI `MeetingRulesEditor.jsx`. `_fetch_schools_and_meetings` must keep selecting `MEETING_COLUMNS`. UI name everywhere: "תוכנית העבודה".
- School card edit mode: plan / allocation / meeting length are drafts (`meetingDrafts`, per year) saved only by "שמור שינויים".

### Direct-edit advisors edit "פרטי ליווי" + "יועצים מלווים" (decided 2026-12-28)
An advisor with `can_edit_school_directly` on **any school they have access to** (`_advisor_has_school_access` — whose card they can open; accompanying it is NOT required, decided 2026-12-28; one rule for every direct-edit path: `schools_router._edits_card_directly` / `_require_direct_edit` — `update_school`, accounts, contact-change decisions, the import's `edit_mode`) edits on the school card every field of both sections: client status, service type, order method, price, access, Gefen programs, accompanying advisors per type (incl. "טרם הוגדר"), allocation, work plan, meeting length. Server: `_check_year_admin_field_access(..., card=True)` adds `_YEAR_ADMIN_DIRECT_EDIT_FIELDS` on `PUT /schools/{id}/year-admin-data` only (never the bulk endpoint); the typed-advisor endpoints (`GET/POST/DELETE /schools/{id}/advisors[/{type}]`) go through `_require_advisors_editor`, and an assigned advisor must be of the caller's org. Frontend: `SchoolPage` `editsAccompaniment`; the advisor's typed-advisor changes are saved last, their own removal very last (it may take away their access). An advisor adding a directory copy keeps the onboarding panel flow. `AddSchoolPage` (`editsAllLivui`) shows such an advisor the three otherwise manager-only fields too: אמצעי הזמנה (sent in `onboarding`), גישה (`restrict_access_to` of the add) and תוכנית עבודה (a `PUT year-admin-data` right after the add — the add gives them access). Tests: `tests/security/test_direct_edit_accompaniment.py`.

### `school_update_requests` — advisors request changes, owners approve
```sql
id UUID PRIMARY KEY
school_id UUID (FK → schools)
requester_id UUID (FK → profiles)
proposed_changes JSONB
status TEXT  -- 'pending' | 'approved' | 'rejected'
reviewer_id UUID
reviewer_note TEXT
original_values JSONB  -- {field: value at submit time} — shown as "before" in the school activity log
field_decisions JSONB  -- {field: 'approved'|'rejected'} — written on review (partial approvals)
created_at TIMESTAMPTZ
resolved_at TIMESTAMPTZ
```
Submit and review both verify the school belongs to the caller's org.

### `school_activity` — "תיעוד פעולות" of the school card's "פרטי בית הספר" tab
```sql
id UUID PRIMARY KEY
school_id UUID, org_id UUID
academic_year TEXT  -- only for year-scoped ("פרטי ליווי" / allocation / duration) changes
actor_id UUID, actor_type TEXT  -- 'user' | 'system' | 'unknown'
source TEXT         -- X-Client-Surface value (school_card | add_school | admin_modal | admin_grid | admin_bulk | admin_undo | import | dashboard | task_resolution | collection | client_card | round_setup) or tasks_contacts_import | calls | update_request
action TEXT         -- created | updated | deleted | restored | file_uploaded | file_deleted ("קבצים" area: changes = {file: {from|to: {file_name, description, uploaded_by_*}}})
changes JSONB       -- {field: {from, to}} — tracked fields that really changed (incl. virtual advisors_<type> id lists)
request_id UUID     -- set when the change came from approving an update request (folded into that request's card)
created_at TIMESTAMPTZ
```
service_role only (RLS on, deny-all policy). Written exclusively via `backend/school_activity.py` → `log_school_activity` / `log_school_activity_bulk` (always non-fatal; an `updated` with no real change is dropped). Tracked: the tab's `schools` columns (`TRACKED_SCHOOL_FIELDS`), its `school_year_admin_data` fields (`TRACKED_YEAR_FIELDS`) and the typed advisor lists. Read via `GET /schools/{id}/activity`, which merges consecutive same-actor/source/year changes within 10 min and interleaves update requests (per-field before/after + decision). **Any new code path that writes the tab's data MUST read the before-state and call `log_school_activity` after its write**, and frontend callers send `X-Client-Surface` (see the list above). Labels/formatting for these fields live in `frontend/src/components/schoolFieldLabels.js` (shared with NotificationsPage).

---

## Academic Years — adding the next year
The years live in `backend/academic_years.py` (`ACADEMIC_YEARS`, `DEFAULT_ACADEMIC_YEAR`, `_ACADEMIC_YEAR_START_GREGORIAN`, `_ACADEMIC_YEAR_PREVIOUS`) mirrored by `frontend/src/constants/academicYears.js` — keep both in sync. Today there are two (תשפ"ו, תשפ"ז). Toward the end of each year the user adds the next one. When they bring it up, they will explain what must be duplicated or carried over for the new year. Apply it by the principles already in the system (per-year rows, inheritance from earlier years, date-window rules such as `get_closure_window` / `has_academic_year_ended`), and check every per-year rule against the new year rather than assuming it. Note: `meeting_plan.gefen_current_separate` ("פגישות גפן ושוטף נקבעות בנפרד") is per year with no inheritance — ask whether to copy it to the new year, or those schools silently go back to one combined meeting.

## Project Structure (current)
```
/
├── .env                          # SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_PAT, CLAUDE_API_KEY
├── backend/
│   ├── main.py                   # FastAPI entrypoint; loads .env from project root; registers routers; prefetches JWKS on startup
│   ├── auth.py                   # JWT verification via Supabase JWKS (ES256); profile cache (5 min)
│   ├── supabase_client.py        # Supabase admin client (service role key)
│   ├── requirements.txt
│   ├── routers/
│   │   ├── schools_router.py     # All school/user/notification endpoints
│   │   ├── analyze_router.py     # File upload + reconciliation + saves to check_logs
│   │   └── contact_router.py     # Contact form → sends email via Gmail SMTP
│   └── logic/                    # ⚠️ DO NOT TOUCH these files
│       ├── file_identifier.py
│       ├── gefen_processor.py
│       ├── kesafim_processor.py
│       ├── payscool_processor.py
│       ├── schoolcash_processor.py
│       ├── reconciler.py
│       ├── excel_exporter.py
│       ├── pdf_exporter.py
│       ├── tikhnun_processor.py
│       ├── tikhnun_exporter.py
│       └── combined_exporter.py
├── frontend/
│   ├── src/
│   │   ├── lib/supabase.js       # Supabase client (anon key)
│   │   ├── main.jsx              # axios interceptor (adds Supabase session token to every request)
│   │   ├── App.jsx               # React Router routes
│   │   ├── pages/
│   │   │   ├── LoginPage.jsx     # supabase.auth.signInWithPassword
│   │   │   ├── DashboardPage.jsx # school list table with search + advanced filters
│   │   │   ├── SchoolPage.jsx    # school detail: 4 tabs (info / meetings / check / history)
│   │   │   ├── MainPage.jsx      # file upload + reconciliation UI
│   │   │   ├── AdminPage.jsx     # owner/manager: manage schools + users
│   │   │   ├── NotificationsPage.jsx
│   │   │   ├── GuidePage.jsx
│   │   │   ├── ContactPage.jsx
│   │   │   ├── AccessibilityStatementPage.jsx
│   │   │   ├── TermsPage.jsx
│   │   │   └── PrivacyPage.jsx
│   │   ├── components/
│   │   │   ├── Sidebar.jsx       # navigation sidebar (dark prop for Dashboard)
│   │   │   ├── ResultsView.jsx
│   │   │   └── ...
│   │   └── hooks/
│   │       └── useFocusTrap.js   # required for all modal dialogs
│   ├── .env.local                # VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY
│   └── vite.config.js
├── CLAUDE.md
└── dev-log.md
```

> **Important:** `.env` is at the **project root**, not inside `backend/`. `main.py` loads it with:
> `load_dotenv(Path(__file__).parent.parent / ".env")`

---

## Auth Flow
- **Login:** frontend calls `supabase.auth.signInWithPassword({ email, password })`
- **Bot check (Cloudflare Turnstile, 2026-12-24):** every `signInWithPassword` / `resetPasswordForEmail` call (LoginPage, ProfilePage, Sidebar) gets a fresh single-use token from `lib/turnstile.js` `getCaptchaToken(container)` and sends it as `captchaToken`; Supabase verifies it ("CAPTCHA protection" in the Supabase dashboard, Turnstile secret there). The switch covers every such call, so **any new frontend call to `signInWithPassword`, `resetPasswordForEmail`, `signInWithOtp` or `signUp` must send a token too**, or it fails once the switch is on. No `VITE_TURNSTILE_SITE_KEY` = no-op.
- **Invitations — one path (`backend/invite_emails.py`, 2027-01-01, after the גפני שלו onboarding):** approving a signup (`signup_router.approve_request`), inviting a user (`POST /schools/users/invite`, also the Excel import), "שלח הזמנה שוב" and the superadmin's "שלח שוב מייל ברכה" (`POST /signup/requests/{id}/resend-welcome`) all go through `invite_emails.create_link` (Supabase `generate_link` — sends nothing, so never Supabase's email rate limit, 30/hour, which stopped the import after 2) + `invite_emails.send` (Gmail from support@, returns whether it went out — shown to the inviter, never swallowed). **Never call `auth.admin.invite_user_by_email` again.** A new user's profile is always `status: "pending"` (the column defaults to `'active'`, which let the approved owner in with no password); `setup-complete` flips it. Links are `/set-password?token_hash=…&type=invite|recovery`: `SetPasswordPage` spends the token only on "אישור" (`verifyOtp`), so an email scanner can't burn it; an expired link offers "שלחו לי קישור חדש" (`resetPasswordForEmail` + Turnstile). Old `#access_token` links still work, and `type=invite` in the hash (read as `lib/supabase.js initialUrlHash` before the client clears it) always shows the form. A signed-in `pending` user is sent to `/set-password` by the Sidebar. The Excel import first runs `POST /schools/users/import/preview` (writes nothing) → `UserImportPreviewModal`. Tests: `tests/test_onboarding_invites.py`.
- **Session:** Supabase issues a JWT (ES256). Frontend stores it automatically.
- **API calls:** `main.jsx` axios interceptor reads `supabase.auth.getSession()` and adds `Authorization: Bearer <token>` to every request.
- **Backend verification:** `auth.py` verifies the JWT using Supabase's public JWKS key (fetched once on startup, cached 1 hour). No network call per request. Fetches `role` from the `profiles` table (cached 5 min per user).
- **Cache invalidation:** `invalidate_profile_cache(user_id)` is called immediately after any role change so it takes effect without waiting for the cache TTL.
- **Cold-load race guard:** `main.jsx`'s request interceptor `await`s the initial `supabase.auth.getSession()` call if it hasn't resolved yet before attaching the token. Without this, a request fired from a component's `useEffect` on a hard/direct page load (e.g. navigating straight to a deep link) can go out before the token is ready, with no `Authorization` header — `HTTPBearer()` in `auth.py` then returns **403** (not 401), which bypasses the token-refresh-and-retry logic in the response interceptor (that logic only triggers on 401). Don't reintroduce a component that fires its own request before this resolves.

---

## Role System
| Role | Can do |
|------|--------|
| `owner` | Everything: create/delete schools, manage users, change roles, approve requests |
| `manager` | Create/edit schools, manage advisors, approve requests (if owner delegates) |
| `advisor` | View assigned schools, submit update requests |

Role is stored in `profiles.role`. Also mirrored in `user_metadata.role` in Supabase auth for fast frontend checks.

**Effective permissions are cached (`schools_router._check_permission`, 60 s, per user + role + org + permission; owners bypass it; an answer reached through a failed lookup is never cached).** Added 2026-11-30 to cut Supabase log ingestion (~80k lookups/day). **Any new code path that writes `permission_settings` or `user_permission_overrides`, changes a user's role, or can change who an org's owner is MUST call `invalidate_permission_cache()` after its write** — otherwise the change takes up to a minute to apply. Tests that write those tables directly must call it too (`tests/conftest.py` clears it between tests). Guarded by `tests/security/test_permission_cache.py`.

**The "device disconnected?" check is cached too (`auth._is_device_revoked`, 60 s, was 5 s — ~66k `user_sessions` lookups/day).** Every path that revokes or re-registers a session must clear it right after its write: `auth.invalidate_device_cache(device_id, user_id)` for one device, `auth.clear_device_cache()` for a bulk revoke (as `sessions_router.auto_disconnect` does) — otherwise a disconnect takes up to a minute. A failed lookup is fail-open and kept only the old 5 s (`_DEVICE_FAILED_LOOKUP_TTL`) — never the full minute, but not 0 either, or every request during an outage would wait out its own 3 s query timeout. Guarded by `tests/test_device_revoked_cache.py`.

**"הרשאות ניהול" — ניהול tabs for one advisor (`backend/admin_access.py`, decided 2026-12-24):** an advisor stays an advisor everywhere and is granted chosen ניהול tabs (+ actions inside them) per user — `user_permission_overrides` rows with `admin_*` keys, written ONLY by `PUT /schools/permissions/admin-access/{user_id}` (owner, or manager with `can_manage_user_permissions`; advisors only; the keys are NOT in `PERMISSION_DEFAULTS`, so role defaults never open them and the generic override endpoint refuses them). Never grantable: גבייה, הרשאות, אינטגרציות, חיובים, הגדרות. Inside a granted tab the scope is the whole org. Owner/manager always pass. **Every endpoint of a ניהול tab checks `admin_access.require_admin_access(db, user, key)` (or `require_any_admin_access`) instead of `_require_manager`** — a tab is offered in the window only when `TABS[...]["available"]` (all its endpoints converted). Live: meetings (`admin_tab_meetings`; `admin_meetings_manage_others` → `schools_router._manages_others_meetings`; the meetings tab also opens every school's card — `_caller_has_school_access`, `list_schools(scope="admin")`), calls (`admin_tab_calls`; `admin_calls_recordings` — also gates AI summaries of colleagues' calls: `list_calls`, `_hide_granted_call_content`), performance (`admin_tab_performance`), tasks + rounds + advisors' tasks (`admin_tab_tasks` = GET/pin via `_require_tasks_view`; `admin_tasks_manage` = every write via `_require_tasks_manage`; twilio stays manager-only). schools (`admin_tab_schools` — view only by default; `GET /schools/year-admin-data` returns an advisor only `admin_access.SCHOOLS_TAB_YEAR_FIELDS` (an allowlist — a new year column stays hidden until listed); the grid is read-only via `SchoolRow readOnly`. `admin_schools_edit` ("עריכה מלאה") = grid cells + bulk edit + accompanying advisors (bulk-field, year-admin bulk, advisor-pending, bulk-assign/unassign) and implies `can_edit_school_directly` in `_check_permission`, so every direct-edit path treats the advisor as a direct editor of every school; writable year fields = `admin_access.SCHOOLS_EDIT_YEAR_FIELDS` (never financial); add / import / delete stay with their own permissions), users (`admin_users_manage` = edit other advisors' name/phone/knowledge areas + invite advisors; never birth date, role, permissions, delete), connections (`admin_connections_manage`; org-wide auto-disconnect stays manager-only), attendance (`admin_attendance_manage`). Acting on another user always goes through `admin_access.require_may_act_on` (other advisors only, never oneself through the admin path). The meetings, tasks and schools tabs open every school's card (`admin_access.CARD_OPENING_KEYS`). `/users/me` returns `admin_tabs` / `admin_actions`; Sidebar + AdminPage filter by them. A role change deletes the user's `admin_*` rows. Tests: `tests/security/test_admin_access.py`. **A grant opens everything its tab uses, not only its own router (2026-12-28, צוריה ברויאר — the round setup's working hours were refused):** endpoints of other routers used inside a tab check the grant too — `GET /org-settings/work-hours` + `POST /org-settings/meeting-rules/preview` (`admin_tab_tasks`), `POST/DELETE /schools/blocked-dates` (`admin_tasks_manage`), the work plan + meeting length from the tasks screens (`admin_access.TASKS_EDIT_YEAR_FIELDS` in `_check_year_admin_field_access`), the "זו אותה פגישה?" answers (`_manages_others_meetings`), the transcript of the advisor's own call (`call_time` → confirmed against the provider's day). **Registry — `backend/role_gated_endpoints.py`:** every endpoint whose code checks the role (inline or via a `_require_manager`/`_require_owner`-like helper) is listed there with the reason it stays owner/manager-only (or that the role only decides what an advisor gets); `tests/security/test_role_gates_registry.py` fails on an unlisted one and on a stale entry. A new endpoint used inside a grantable tab must check `admin_access`, never the role; one that really is manager-only goes into the registry with its reason. Frontend: a call a scoped advisor never needs (manager-only data) is skipped, not left to 403.

**Approval delegation:** An owner can set `delegate_approvals_to_managers = true` in their profile. When set, managers are also included in the approver list and receive notifications for pending update requests.

---

## Advisor Assignment Rules

- Any advisor can be assigned to an **unlimited number of schools**. There is no restriction on how many schools a single advisor manages.
- Assignments live in the `advisor_schools` junction table. The backend uses `upsert` so assigning the same advisor twice is safe (no duplicate error).
- An advisor sees a school if: (a) `restrict_access_to` is null (open to all), OR (b) the advisor's UUID is in `restrict_access_to`, OR (c) there is a row in `advisor_schools` for that advisor+school pair.
- The `AdvisorSearch` dropdown in frontend must **never filter out** users based on existing assignments — show all users always. Duplicate prevention is handled by the backend upsert.

### יועץ מלווה "טרם הוגדר" (`backend/advisor_pending.py`, `advisor_pending_alerts.py`; frontend `constants/advisorPending.js`)
- **Why (2026-12-02, גפני שלו):** a new client's accompanying advisor isn't always known when it is added, but an active client must have one per active service type. `schools.advisor_pending_types` (TEXT[], not per year — like the typed advisor tables) = the types deliberately saved with none. **A type is pending only while marked AND its list is empty** (`pending_types`); every assign path also drops the mark (`clear_pending`: POST advisors/{type}, bulk-assign, `_apply_onboarding`).
- **Choosing it:** `AdvisorSearch` `onPendingChange` ("טרם הוגדר" option; the caller clears the advisors itself) on every surface that picks accompanying advisors: school card edit + `DirectoryOnboardingPanel`, `AddSchoolPage`, the admin modal, the admin grid cell (`PUT /schools/advisor-pending` {school_ids, advisor_type, pending}, manager+, bulk; marking skips a school that has an advisor of that type), `SchoolImportProblemsModal`. Saved through `SchoolIn.advisor_pending_types` (so: who may edit the card directly / `can_add_school` for an add). `_require_onboarding_complete(..., pending=)` and every client "active needs an advisor" check accept a pending type.
- **No booking link for those meetings** (a link offers the advisor's calendar) — per meeting part (`blocked_parts`: a גפן+שוטף school with only גפן pending can still get a שוטף request): task pre-check problem `advisor_pending` (blocking, any advisor mode, fix = save an advisor on the card; replaces `missing_advisor` for that type), send skip `advisor_pending` (`_queue_messages_for_schools`, also the plain `{booking_link}` path), direct coordination 400 `advisor_pending`, the agent refuses, round status `advisor_pending` (not `needs_request`; `advisor_pending_parts`). Staff-created meetings are not blocked. An unmarked empty list keeps the old behavior.
**Superadmin "מצב תמיכה" — entering any org as its owner, silently (`backend/support_mode.py`, decided 2026-12-31):** for support, routine maintenance and onboarding an org behind the scenes. ניהול מערכת → "ארגונים" (`SupportOrgsPanel.jsx`; an approved signup card's org name too) → `POST /signup/support/enter` → the tab keeps `gefen_support_org` in sessionStorage and `main.jsx` adds `X-Support-Org` to every axios request. The `_support_mode` middleware in `main.py` (registered BEFORE `CORSMiddleware`) verifies the caller with `auth.verify_support_request` (token + DB `is_superadmin`, org exists) and sets a contextvar; `get_current_user` then returns that org, `role="owner"`, `full_name="מערכת"`, `support_mode=True` (a header without the mark → 403). No time limit; the org gets no notification and the superadmin is never a member. **Nothing may name the superadmin inside the org:** every postgrest POST/PATCH/PUT in support mode goes through `support_mode.scrub` (in `supabase_client`'s execute patch) — the superadmin's id is removed from the payload (value → NULL, list item dropped, nested JSON too) except in `PRIVATE_TABLES` (their own state / internal run state / the superadmin-only "תקלות" tables `error_reports` + `error_groups`, so a crash met in support mode — even during a view — is still reported); `SILENT_TABLES` (`notifications`, `mention_notifications`) are never written. `school_activity` / `meeting_activity` record `actor_type="system"` (shown "המערכת"); `school_notes` / `school_files` / `partial_row_updates.author_id` are nullable since 2026-12-31 — NULL = "מערכת", edited/deleted by the owner only. `_get_owner_id` resolves the org's real owner in support mode. The note/card email composer (`note_emails_router`) and the personal area (`personal_router`) are refused (`support_mode.refuse_in_support_mode` — no mailbox / personal area there). **A view writes nothing:** a GET in support mode is a "view" — every DB write is skipped (`support_mode.skip_write`; answered with the caller's own payload so code keeps working), except `PRIVATE_TABLES` and `INFRA_TABLES` (locks, calendar tokens, the calls lease); "adopt" from a browsing screen sends `?view=true` (DirectoryPage, ClientEntitiesTable) and in support mode only returns an existing copy (409 `support_view_only` otherwise). **Outward sends are asked BEFORE anything runs:** `support_mode.SEND_ROUTES` lists every endpoint that may send outside (categories `school_messages` / `advisor_calendars` / `user_invites`, incl. side effects such as auto-completing a meeting → its Outlook event); without its categories in `X-Support-Confirm-Send` the middleware answers 409 `support_confirm_send` and `main.jsx` asks (`SupportSendConfirmDialog` — "כן, הפעם" / "…ואל תשאל שוב עד היציאה" (sessionStorage) / "ביטול" = nothing saved or sent), then re-sends. The net under it: `install_outward_guards` (httpx `Client.send` → Resend, Graph writes except subscriptions, Twilio, Supabase invite; `smtplib` to non-internal recipients) raises `SupportSendBlocked` for an unconfirmed category and records `blocked_send` in the private log — **a new endpoint that may send outside must be added to `SEND_ROUTES`.** Worker threads started from a request use `contextvars.copy_context().run` so they stay in support mode (task send, Outlook-move call resync); any new `threading.Thread` must do the same. Storage paths aren't covered — **any new code that records "who" outside a DB write must use `support_mode.actor(user_id)`.** Private log `support_access_log` (service_role only, deny-all RLS), grouped by **visit** (`visit_id` = the id of the visit's `enter` row, returned by `/support/enter`, kept with the org in sessionStorage and sent as `X-Support-Visit`): enter / exit / action / blocked_send. An `action` is recorded only for a request that really changed the org's data — the DB layer collects the tables it wrote (`support_mode.note_write` / `writes()`, PRIVATE/INFRA tables excluded) into `tables`; device registration, previews and exports leave no row. A write made after the answer went out (BackgroundTasks / threads — e.g. a check saved by `_process`) is added to the same request's row, or creates it (`finish_request` + `flush_action`, upsert by row id under the request's lock). UI: ניהול מערכת → ארגונים → a visits table (`GET /signup/support/visits`, 50 per page, `before` cursor) + "פירוט" (`GET /signup/support/visits/{id}/actions`, ≤2000, school name from the path; `SupportVisitActionsModal.jsx`, Hebrew table names in `TABLE_LABEL`). In support mode `POST /sessions/register` writes nothing (it would list the superadmin under the org's "חיבורים") and the own time clock `/attendance/my…` is refused. Tests: `tests/security/test_support_mode.py`.

- **Daily alert:** always on, every org, Sun–Thu from 08:00 Israel (a missed hour caught up the next hour, until 20:00), **only when the list isn't empty**, to every owner/manager; inside the `tasks-recompute-progress` cron but only on the first ticks of each hour (`hourly_tick` — the other ticks make no query; a whole-org school list every 5 minutes would only add load). The list (`schools_without_advisor`, live via `GET /schools/advisor-pending`) = active client schools active in `DEFAULT_ACADEMIC_YEAR` with a required type without an advisor — marked or not ("חסר (לא סומן)" — the safety net for the old save paths that skip the frontend check). `advisor_pending_alerts` (UNIQUE org+user+date+kind, service_role only, deny-all RLS) = claim + popup state; notification type `advisor_pending_daily`; cleared when the list empties. The popup rides on the existing `overdue-status/popup-due` poll (`?include_advisor_pending=true`, sent by the Sidebar on load and every 5th poll only → `advisor_pending_popup_due`; popup-shown kind `advisor_pending`) — no second poll. `AdvisorPendingPanel` sets an advisor in place (surface `advisor_pending_alert`).

---

## API Endpoints

### Schools & Data
```
GET    /schools/                          → list schools (filtered by role + restrict_access_to)
POST   /schools/                          → create school (manager+)
PUT    /schools/{id}                      → update school (manager+)
DELETE /schools/{id}                      → delete school (manager+)

GET    /schools/{id}/accounts             → list gefen accounts (divisions)
POST   /schools/{id}/accounts             → add division (manager+)
PUT    /schools/{id}/accounts/{acc_id}    → edit division (manager+)
DELETE /schools/{id}/accounts/{acc_id}    → remove division (manager+)

GET    /schools/{id}/advisors             → list assigned advisors (manager+)
POST   /schools/{id}/advisors             → assign advisor (manager+) — uses upsert, safe to call twice
DELETE /schools/{id}/advisors/{uid}       → unassign advisor (manager+)

GET    /schools/{id}/logs                 → check history for school

GET    /schools/{id}/meetings/{mid}/activity → meeting activity log ("תיעוד פעילות", ⋯ menu in every meetings table)
GET    /schools/{id}/activity            → school-card change log ("תיעוד פעולות" button in the "פרטי בית הספר" tab)
GET    /schools/meetings/{mid}/messages  → emails sent for a meeting + uploaded/missing files per year ("נשלח ל..." popover)
POST   /schools/meetings/{mid}/request-missing-files → re-request missing files, each recipient only their own; optional body {recipient_email}
PATCH  /schools/meetings/{mid}/uploaded-files/{fid}/coverage → advisor confirms a finance file also serves a division; body {division} (null clears)

GET    /schools/{id}/year-closure-notes?academic_year=   → signed "סגירת שנה" notes
POST   /schools/{id}/year-closure-notes                  → add note (author = caller)
PATCH  /schools/{id}/year-closure-notes/{note_id}        → edit own note only
DELETE /schools/{id}/year-closure-notes/{note_id}        → delete own note (legacy no-author: owner only)

POST   /schools/{id}/update-requests     → advisor submits change request
GET    /schools/update-requests           → list requests (manager+ sees all; advisor sees own)
PATCH  /schools/update-requests/{req_id} → approve/reject (manager+); approved changes are applied immediately

GET    /schools/notifications             → pending count + items for current user

POST   /schools/import                   → bulk import schools from Excel file (manager+)
```

### Users
```
GET    /schools/users/me                  → current user profile
PATCH  /schools/users/me/settings         → delegation setting (owner only)
GET    /schools/users/all                 → all users (manager+)
POST   /schools/users/invite              → invite new user by email (manager+) — sends Supabase magic link
PATCH  /schools/users/{id}/role           → change role (owner only); invalidates profile cache immediately
PATCH  /schools/users/{id}               → update full_name (manager+)
DELETE /schools/users/{id}               → delete user (owner only); cannot delete yourself
```

### Reconciliation
```
POST   /analyze/upload                   → upload files → { run_id }
GET    /analyze/result/{id}              → { status, summary, rows_..., download_url }
GET    /analyze/download/{id}            → Excel file download
```

### Contact
```
POST   /contact/send                     → send contact form email via Gmail SMTP
```

---

## PostgREST Query Rules (IMPORTANT — prevent data bugs)

**Never use nested PostgREST joins to fetch profile data.** The pattern `.select("*, advisor_schools(advisor_id, profiles(...))")` is unreliable in the Supabase Python client — it sometimes silently returns empty profile objects.

**Always use the two-step pattern:**
```python
# Step 1: fetch the primary table with foreign key IDs only
rows = db.table("schools").select("*, advisor_schools(advisor_id)").execute().data

# Step 2: collect all referenced IDs, then fetch profiles in one query
all_ids = list({row["advisor_id"] for s in rows for row in s.get("advisor_schools", []) if row.get("advisor_id")})
if all_ids:
    profiles_map = {p["id"]: p for p in db.table("profiles").select("id, full_name, email").in_("id", all_ids).execute().data}
    for school in rows:
        for row in school.get("advisor_schools", []):
            row["profiles"] = profiles_map.get(row["advisor_id"])
```

This pattern is used in `list_schools()` and `list_logs()` and must be followed for any new endpoint that needs to join `profiles`.

**Large id lists in `.in_()` are auto-chunked.** Supabase's gateway rejects a request URL with ~650+ UUIDs in one `in.(...)` filter (bare 400 Bad Request — and most enrichment call sites swallow it as non-fatal, so data silently disappears). `supabase_client.py` patches postgrest's `execute()` to split any `.in_()` over 200 values into several requests and merge them (rows, `count`, `order`, `limit`/`offset`). So: always pass id lists via `.in_()` — **never** embed an id list inside an `.or_()` string (`id.in.(...)`) or any other hand-built filter string, since those can't be split. `postgrest` is pinned in `requirements.txt` because of this patch; `backend/tests/test_in_filter_chunking.py` guards it — re-run it after any supabase/postgrest upgrade.

**The 1,000-row cap is auto-paginated too.** PostgREST silently truncates every response at 1,000 rows (db-max-rows) — no error. The same `supabase_client.py` patch re-fetches any GET that returns exactly 1,000 rows (or asked for `.limit()` > 1,000) in pages ordered by the caller's `order` + the table's primary key (tie-breaker), so a plain `.execute()` now returns every matching row. Consequences: (1) no manual `.range()` paging loops are needed (`_fetch_all_rows` is now a single `execute()`; a manual loop over an auto-chunked `.in_()` query is quadratic — don't write one); (2) **when creating a table whose primary key is not a single `id` column, add it to `TABLE_PRIMARY_KEYS` in `supabase_client.py`** — `backend/tests/test_row_cap_pagination.py` compares the map to the live DB and fails otherwise; (3) `.single()`/`.maybe_single()` and `.rpc()` are not covered — an RPC returning a set > 1,000 rows is still capped.

---

## Core Business Logic (DO NOT MODIFY)

### File Types
The system receives 2-3 files per run:

**Gefen files** (one or two):
- Format: XLSX with a sheet named `דיווח ביצוע`
- One file = one school division (תיכון / חטיבת ביניים)

**Finance files** (one):
- **Kesafim2000:** XLS that is actually Hebrew TSV (encoding: iso-8859-8)
- **PaySchool:** XLSX with sheet named `Data`
- **SchoolCash:** XLSX

### File Identification
```
if extension == '.xls' → Kesafim2000
if extension == '.xlsx':
    if 'דיווח ביצוע' in sheets → Gefen
    if 'Data' in sheets → PaySchool
```

### Planning File (תכנון תקציבי)
Optional file, XLSX format, 2 sheets: `הכל` and `פירוט המענים`.
- **Required on first check** for a division; optional on subsequent checks.
- A single planning file can contain **multiple budgets** (e.g., גפן + דוקאטי + תנופה).

**Multi-budget detection** (from `הכל` sheet):
- Scan col A from row 2 (after header); each new unseen name where col H > 0 = one budget.
- Stop when col A repeats a seen name.
- Column indices (0-based): H=7 (גובה תקציב), L=11 (סכום שתוכנן), S=18 (סכום שדווח), T=19 (אחוז דיווח).

**Budget tab name** = `normalize_budget_name(raw_name)` from `backend/zihuy_core.py`:
- "תקציב גפ\"ן" → "גפן", "תקציב סל דוקאטי" → "דוקאטי", etc.

**Per-budget metrics:**
- `sum_chayav`: filter `פירוט המענים` rows where col A = budget name AND col R (index 17) has value → sum col N (index 13, עלות למרכיב; col P when N is empty), rows chosen by `analyze_router._ComponentDedup` (see below).
- `nikuy`: run `zihuy_core.identify()` on doch files → filter rows by normalized budget name → sum `nadche` (col_stat starts with "נדחה:") + `lelo_koved` (col_file == "לא") − `overlap`.
- `pct_tanuz` = (S − nikuy) / sum_chayav

**Multi-budget result structure** added to `tikhnun` dict:
```python
tikhnun["budgets"] = [
    {
        "name": "גפן",          # normalized (tab display)
        "raw_name": "תקציב גפ\"ן הכללי",
        "overview": {
            "budget": H,        # גובה תקציב
            "planned": L,       # סכום שתוכנן
            "pct_plan": L/H,    # אחוז תכנון
            "sum_divuach": S,   # סכום שדווח
            "pct_divuach": T,   # אחוז דיווח כללי (fraction)
            "sum_chayav": ...,  # סכום חייב בדיווח
            "pct_tanuz": ...,   # אחוז דיווח למודל תמרוץ (None if no doch)
        },
    },
    ...
]
```
Present only when 2+ budgets detected. Frontend checks `tikhnun.budgets?.length > 1` to show budget selector pills in the סקירה tab.

**"יוזמות וצרכים" — "בתכנון" per report code (2026-12-22, school 681379):** one response may hold several components with different codes (e.g. כיבוד 68 + נלוות 69); its rows repeat cols A–J and col P (= the WHOLE response's cost), only col N ("עלות למרכיב") and col R differ. `analyze_router._planned_by_code` is the one rule: a response with component costs is counted per component (N) under its own code — every component row counts (two identical-looking rows are two components), and a response split between baskets takes its components from the first basket and keeps the sum of the baskets' P; without them — its first row's P, as before. "טרם דווח" (`_filtered_plans`), `sum_chayav` (pct_tanuz) and `nihul_summary` choose their rows with `_ComponentDedup` (2026-12-22, school 212274 — 743492 = 2 × "מרחבי למידה 40,000" was counted as 40,000): a split response's components count once, from the first basket that lists them; identical-looking components within one basket each count. `tikhnun_processor` (logic/, untouched) credited the first row's code with the whole P, so `_fix_root_yozma` re-counts the root `yozma_03/04` (single-budget tab + downloads) in `_compute_multi_budget_tikhnun`, and `_compute_per_budget_yozma` uses the same rule. Saved checks: `backend/backfill_yozma_components.py`. `tests/test_yozma_components.py`.

**"תקציב קבוע" drill-down (`backend/kvua_plans.py`, 2026-12-15):** each `kvua_rows` row carries `plans` (+ `plans_total`, `plans_office_total`), attached in `analyze_router._finalize_tikhnun_metrics`. A plan belongs to a row when `פירוט המענים` col F (basket, normalized like tikhnun_processor: STEM / "סל " / רווחת התלמיד) + budget + stage match; component rows of one plan are merged (col P once). Plans without a report code (office answers) are listed apart in `office_plans` ("מענים משרדיים שאינם חייבים בדיווח"; sum = `plans_office_total`). Reported amounts come from the "טרם דווח" rebuild (`_plan_divuach`). **A plan split between baskets (`split`: `plan_total`, `fixed_total`, `flexible_total`, `plan_divuach`):** its reports fill the fixed part first, up to the fixed planned amount — only the rest is flexible (decided 2026-12-16; NOT a proportional share); several fixed baskets of one plan share the fixed part by col P. An office answer split between baskets is matched by budget + name + number + col O. **"רווחת התלמיד" shows only a note** (`KVUA_WELFARE_NOTE` / `_KVUA_WELFARE_NOTE`): the basket mixes fixed and flexible money and no Ministry file says which plans are fixed. `plans_v` (now 3) marks the breakdown version; `backend/backfill_kvua_plans.py` refreshed saved checks from their stored files (backups in `backups/`; 9 checks with lost hand-classifications skipped). Shown by `ResultsView.jsx` `KvuaPlansPanel` and under the main table in the Excel/PDF (`tikhnun_exporter._write_kvua_plans` / the PDF kvua section — edited with the user's approval). Checks saved before it have no `plans` (rows not expandable).

### Zihuy Core (`backend/zihuy_core.py`) — Row Budget/Stage Identification
Identifies which budget+stage each doch row belongs to. Called from `analyze_router._compute_multi_budget_tikhnun`.

```python
results_clean, warnings, missing_budgets, all_budgets = identify(doch_paths, plan_fpaths)
```

Each row in `results_clean` has:
- `r['budget']`: raw budget name from `פירוט המענים`
- `r['stage']`: 'תיכון' | 'חטיבת ביניים' | 'יסודי'
- `r['orig']`: tuple of raw values — orig[11]=amount, orig[12]=status, orig[13]=file_exists

3-step identification per row:
1. Plan number (col J in doch → match `פירוט המענים` col J)
2. Unique type name (`UNIQUE_TYPE` dict)
3. Report code (col B in doch → match `פירוט המענים` col R)

Rules: חוק הרצף (group completion), Microsoft rule (מענה משרדי groups), last-open-combo rule at file edges.

`normalize_budget_name(raw)` maps raw budget names to display names:
- "גפ\"ן" / "גפן" → "גפן"
- "תנופה לצפון" / "תנופה" → "תנופה"
- "חירום מחוזי" / "גפן חירום" → "גפן חירום"
- "דוקאטי" / "סל דוקאטי" → "דוקאטי"
- "פל\"ג" / "פלג" → "פל\"ג"

### The Reconciliation Key (CRITICAL)
```
ichud = supplier_number + "-" + invoice_number + "-" + report_code + "-" + amount
```

### Division Report Codes

Report-code classification is **school-year-scoped** (see "Academic Year System" below). `backend/logic/reconciler.py` and `backend/zihuy_core.py` each hold two parallel sets — תשפ"ו (default/legacy) and תשפ"ז — selected automatically per check via the existing `academic_year` mechanism (`backend/academic_years.py`). `reconciler.reconcile()` / `_filter_by_division()` and `zihuy_core.resolve_stage()` / `get_stage_from_json()` / `get_stage_junior_ambiguous()` / `identify()` all take an optional `academic_year` parameter that defaults to the תשפ"ו lists when `None`/unrecognized, so any caller that omits it reproduces today's exact תשפ"ו behavior. `analyze_router.py` passes the live `academic_year`/`expected_year` value at every call site.

```python
# תשפ"ו (default — used when academic_year is None/unrecognized)
TIKKON_ONLY  = [48,54,55,58,59,61,62,66,76,87,91,92,94,95,96,97,98,99,100,
                101,102,103,104,105,106,107,108,109,110,111,112,113,114,115,
                116,117,118,119,120,121,122,123,124,125,127,136,137,138,139,
                140,141,142,148,150,152,154,156,158,160,162,164,165,167,169,
                183]
# 183 added 2026-12-23 (both years, via TIKKON_ONLY): not in the code files,
# reported in Gefen files — תיכון only (the user checked it)

BEINAYIM_ONLY = [43,44,45,46,47,49,50,51,52,53,56,57,60,63,64,65,67,68,69,
                 70,71,72,73,74,75,77,78,80,81,83,84,85,88,89,90,126,128,
                 129,130,131,132,133,134,135,147,149,151,153,155,161,166,168,
                 145,178,182,186]
# 149 ("עמלות אשראי") added 2026-12-03: not in the תשפ"ו code file, but reported in
# תשפ"ו Gefen files — יסודי + חטיבת ביניים, as in תשפ"ז
# 145/178/182/186 added 2026-12-22 (both years, via BEINAYIM_ONLY): not in the code files,
# reported in Gefen files — יסודי + חטיבת ביניים only (the user checked them)

SHARED = [157, 159, 163]

# תשפ"ז — code 149 is new, and codes 157/159/163 move from SHARED (all stages) to
# being beinayim-only (יסודי + חטיבת ביניים, NOT תיכון) — confirmed against נספח ט"ז.
# TIKKON_ONLY_TASHPAZ = TIKKON_ONLY (unchanged)
# 170 ("ניהול ותפעול - העסקת כח אדם", מענה רשות/בעלות): not in נספח ט"ז of 13.10.26 but
# reported in Gefen — יסודי + חטיבת ביניים only (decided 2026-12-03)
BEINAYIM_ONLY_TASHPAZ = BEINAYIM_ONLY + [157, 159, 163, 170]  # 149 is in BEINAYIM_ONLY
SHARED_TASHPAZ = []  # no codes are shared across all stages in תשפ"ז
```

**Unknown report codes (2026-12-03, school 210641):** a numeric code in no list of the check's year (`reconciler.unknown_code_mask`) is left out of the comparison on **both** sides inside `reconcile()` — it used to be dropped from the finance side only (`_filter_by_division`), so a row present in both files showed as "in Gefen, not in finance" and a finance-only row vanished silently. The check stores `summary.unknown_report_codes` `[{code, description, gefen_rows, finance_rows}]` + `finance_rows_unknown_code` (absent when none — every other summary is unchanged); those finance rows never count as a stage filter (the "עבור תיכון + יסודי/חטיבה" wording, screen + PDF). The user gets a popup when the check ends (`UnknownReportCodeModal`, "צור קשר" prefilled via `location.state.contactPrefill`) and a lasting note in סקירה/השוואה and the downloads; every superadmin gets a `unknown_report_code` bell notification and support@gefenai.co.il an email with the same wording (`backend/unknown_report_codes.py`, non-fatal, once per finished check). **To add a code:** both `logic/reconciler.py` and `zihuy_core.py` lists of the year (+ `Gefen-Codes/<year>/gefen_codes_by_stage.json`).

**When the user asks about new/unknown report codes ("קודי דיווח חדשים", "קודים לא מוכרים") — always answer with this table (decided 2026-12-22):** only codes that are unknown RIGHT NOW (re-check each against `reconciler.known_report_codes(year)` of the check's year — a code already added is never listed again). Sources: `check_logs.summary.unknown_report_codes` (checks since 2026-12-03); older checks have no such field and need a scan of their stored files. One section per code — heading: code, its Gefen description, academic year — and one row per check with the columns: בית ספר | סמל | רשות | בעלות | תוכנת כספים | שלב לימוד | חשבונות בגפן | מועד הבדיקה | איפה הופיע. רשות = `school_directory.education_authority`, בעלות = `school_directory.ownership_name` ("—" when the school isn't in the directory); תוכנת כספים = the check's finance file type (`summary.finance_type`); שלב לימוד = the card's `ministry_stage` + the directory's grades in parentheses (`grades_raw`); חשבונות בגפן = `gefen_accounts.resolve_year_accounts` for the check's year; מועד = Israel time; איפה הופיע = רק בגפן / רק בכספים / בשניהם with (Gefen rows / finance rows) — "גפן" = the דיווח ביצוע file, not the planning file. Read-only queries only. Under the tables, a short note of what the columns suggest (e.g. a code seen only in יסודי schools).

**157/159/163 in תשפ"ז — confirmed, not a ministry-file error:** in תשפ"ו these three codes are shared across all three stages (`SHARED`, including תיכון). For תשפ"ז, נספח ט"ז was re-verified directly against the ministry guide and confirmed: these codes belong **only** to יסודי/חטיבת ביניים, not to תיכון. This is reflected by moving them into `BEINAYIM_ONLY_TASHPAZ` and leaving `SHARED_TASHPAZ` empty — תיכון no longer recognizes these codes at all in תשפ"ז. (An earlier version of this doc kept them shared with תיכון as a safety margin, before the ministry guide was re-checked — that is no longer the case; do not revert to the old "keep them shared" behavior.) `backend/zihuy_core.py`'s `CODES_JSON_TASHPAZ['תיכון']` is accordingly its own explicit 64-code list (not a reuse of `CODES_JSON['תיכון']`, which still has 67 for תשפ"ו).

### Amount Normalization
```python
def normalize_amount(val):
    if pd.isna(val) or str(val).strip() == '': return ''
    s = str(val).replace(',', '').strip()
    try:
        f = float(s)
        return str(int(f)) if f == int(f) else f'{f:.2f}'.rstrip('0').rstrip('.')
    except:
        return s
```

---

## Output Excel Structure
6 sheets, all RTL (`ws.sheet_view.rightToLeft = True`):
1. **גפן 1** (orange header)
2. **גפן 2** (orange)
3. **כספים 1 / פייסקול 1** (blue header)
4. **כספים 2 / פייסקול 2** (blue)
5. **קיים בכספים אך לא בגפן** (red, or green ✓ if empty)
6. **משויך בגפן אך לא בכספים** (red, or green ✓ if empty)

**Downloads must show exactly what the check's screen shows (2026-12-03, school 210641).** The השוואה downloads (`/download`, `/pdf`, `/excel-combined`, `/pdf-combined`) use the per-budget results: with no `budget` they take the screen's first pill (`analyze_router._default_hashva_budget` ↔ `ResultsView.jsx` HashvaTab `pillBudgets` — keep in sync), all stages of the budget, and a budget that couldn't be checked prints its "לא ניתן היה לבצע השוואה…" text, never "✓ אין פערים" (`hashva_not_checked`). The יוזמות percentage comes from the saved incentive answer, read when the result opens (`ResultsView` prefetch); an unanswered one asks before downloading יוזמות. `tests/test_export_consistency.py` guards it.

---

## UI Requirements
- **RTL layout** throughout — `dir="rtl"` on all page roots
- All user-facing text in **Hebrew**
- All code, variables, comments in **English**
- All explanations to the user in **Hebrew**
- Sidebar: dark mode (`<Sidebar dark />`) on DashboardPage and ClientPage (district/ownership card); white on all other pages

### Every delete asks first — HARD RULE (decided 2026-12-22)
Any delete button/icon (✕, 🗑, "מחק", "הסר" of saved content — a note, file, meeting, contact, row, task, template, etc.) must open a confirmation dialog before anything is deleted; nothing is deleted on the first click. Applies to every new feature and to any existing delete found without one (fix it or report it).
- Reuse an existing dialog — `DeleteConfirmDialog` (`components/meetings/noteDialogs.jsx`) or the pattern of `SchoolFilesSection.jsx`: `role="alertdialog"`, `useFocusTrap`, focus starts on "לא"/"ביטול" so Enter / Esc / a backdrop click keep the item; the dialog names what is deleted (and whose, when it's another user's).
- Render it with `createPortal(..., document.body)` when it may sit inside a `glass-card` / any `backdrop-filter` or `transform` ancestor (a `fixed` dialog is trapped inside that box), and stop `keydown` propagation around it when it opens over another modal (React bubbles through portals — Esc would close the outer modal too).
- Not needed for discarding an unsaved draft the user is typing right now (e.g. cancelling a new row) — only for things already saved.

### Polling the server on a timer — always `hooks/usePolling.js` (2026-12-23)
Tabs left open at night/weekends were most of Supabase's requests (~13K/hour with nobody working). Every timer that asks the server goes through `startPolling` / `usePolling` (`useMeetingsPolling` wraps it): a hidden tab asks nothing (return = immediate refresh), 30 min without mouse/keyboard = every 5 min (`idleMs`; the Sidebar uses 4 min because a meeting reminder's window can be 5). **Never add a raw `setInterval` that calls the server.** Short-lived polls of one job (a running check, a calendar-sync window) are exempt.

### Old browsers — `frontend/src/legacy-colors.css` (do not remove)
Tailwind 4 writes every color as `oklch()`, which Chrome < 111 (Chrome 109 is the last on Windows 7 — common on school computers) ignores: a white-on-blue button becomes white-on-white (2026-11-12, "בחר מועד" invisible on a school's booking page). `legacy-colors.css` (imported right after `tailwindcss` in `index.css`) redefines the whole `--color-*` palette in hex inside `@supports not (color: oklch(0% 0 0))`, so only such browsers use it. It is generated — after upgrading `tailwindcss`, re-run `node scripts/gen-legacy-colors.mjs` in `frontend/`. Custom colors in our own CSS should be hex/rgb, not oklch.

### MeetingRow Auto-Save Pattern (IMPORTANT)
`MeetingRow` saves via `handleRowBlur` — fires when focus leaves the `<tr>`.

**Critical exception:** any field using `onMouseDown` + `e.preventDefault()` (dropdowns, modals, popovers) prevents focus movement, which means `handleRowBlur` **never fires** for that interaction. The draft is updated locally but never sent to Supabase.

**Rule:** these fields MUST call `saveDraft(nd)` immediately on change — do NOT rely on blur.

Fields currently requiring this pattern (all fixed):
- `ParticipantsSelector` → `onChange` ✓
- Notes button → callback passed to `onOpenNotes` ✓
- `AdvisorCell` → `onChange` ✓
- `MeetingTypeSelect` → `onChange` ✓
- `DatePickerPopover` → `onChange` ✓ (was already correct)
- `StatusPicker` → `onMouseDown` ✓ (was already correct)

If you add a new interactive element to `MeetingRow` that uses `onMouseDown` + `e.preventDefault()`, always call `saveDraft(nd)` directly — never assume blur will handle it.

**Blur only saves real edits:** `handleRowBlur` compares `BLUR_SAVED_FIELDS` (user-editable fields, `MeetingRow.jsx`) with the last saved values — not the whole `meeting`, whose server-maintained fields change constantly through polling and would make an untouched row re-send its stale draft and re-sync Outlook. A new row field that relies on blur to save MUST be added to `BLUR_SAVED_FIELDS`.

### Meetings Feature — Changes Apply Across All Three Scheduling Surfaces (MANDATORY)

Meetings can be scheduled/edited from **three separate places** in the app, all built on the shared `MeetingsTable.jsx` / `MeetingRow.jsx` components:
1. **כרטיס בית ספר** — `SchoolPage.jsx` (meetings tab; school is implicit, advisor defaults to first linked advisor but is still editable)
2. **אזור אישי** — `PersonalMeetingsTab.jsx` (rendered inside `ProfilePage.jsx`; advisor is implicit — always the current user; school is picked via `SchoolPickerModal`)
3. **ניהול** — `AdminMeetingsTab.jsx` (rendered inside `AdminPage.jsx`; neither school nor advisor is implicit)

**Rule:** whenever the user requests *any* change related to meetings (בקשה שקשורה לפגישות) — a bug fix, a new field, new validation, a new button/action, a UI tweak — treat it as applying to **all three surfaces above**, not just the one mentioned or the one currently open, unless the user explicitly says otherwise.

**Exception — field/context mismatches:** some fields or behaviors are only relevant/visible in some of the three surfaces (e.g. the advisor picker doesn't exist in אזור אישי since the advisor is always the current user; the school column doesn't exist on כרטיס בית ספר since the school is implicit). If a requested change doesn't map cleanly onto one or more of the three surfaces because of a mismatch like this, **stop and ask the user** what to do there instead of guessing or silently skipping it.

### Meetings downloads (Excel / PDF) — one format, one module
Every meetings download (admin whole table + marked rows, personal marked rows, school card, district/ownership card) goes through `components/meetings/meetingsExport.js` + `MeetingsExportButtons.jsx` — never build a meetings file inline. Schools: `buildSchoolMeetingsTable` (15 columns; name as in the national directory via `POST /schools/meetings/export-info`, org-scoped; "סה"כ שהושקע" bold). District/ownership: `entityMeetingsTable` (first column מחוז/בעלות). Rows = what the table shows (`MeetingsTable` `onDisplayedMeetingsChange`), or the marked ones ("סמן פגישות" — `MeetingsExportButtons` `selection`, on every meetings surface; in admin/personal the marked-rows reminder + delete sit in the same row and act on exactly the marked rows the table shows). Excel is built on the server (`POST /schools/export-xlsx` — the browser xlsx library can't write bold; each column as wide as its widest cell), PDF by `POST /schools/export-pdf` (long cells wrap — `_he_wrapped`).

### Meeting import — "יועץ מבצע" in past mode (`advisor_link_mode`)
Past imports ask "link" (default in the UI) or "text". `link`: exact email / unique full name (`_resolve_advisor_match`, whitespace-collapsed) → `advisor_ids`; else an `advisor_unmatched_past` problem, grouped by value in `MeetingImportProblemsModal` (pick a user or `advisor_keep_text`; `_suggest_advisor_match` only suggests). Missing `advisor_link_mode` = "text" (old behavior). The file's text is always kept in `import_raw.advisor`; commit returns `free_text_advisor_rows` for the Excel download. Commit takes the advisor only from the validated `data_ctx`, never the raw `resolved_advisor_id`.

### Shared meetings (2+ performing advisors) — one advisor's delete/move (`backend/shared_meetings.py`)
- **Delete:** `DELETE /meetings/{id}` → 409 `multiple_advisors` while 2+ advisors (who are still org users) perform it; an advisor may only `/leave`, owner/manager pass `confirm_all=true`, the creator's own <24h draft passes `discard_draft=true`; an advisor not on the meeting → 403. UI: `SharedMeetingDeleteModal` (held in `MeetingsTable`); pages' `onDelete` must reject on failure. `cancel_user_future_meetings` only removes the user from shared meetings.
- **Outlook (`_reconcile_meeting_from_outlook` + pure `shared_meetings.decide`):** event gone for one advisor → only they leave (`advisor_left`, source outlook; nothing is written to other calendars); gone for all → `cancelled`. Moved by one → meeting + the other advisors' events (`sync_meeting_update(only=…)`) + `notify_moved`. Applied only after re-reading the meeting AND the events under `calendar_sync_lock`.
- **`calendar_sync[advisor].event_time`** = [date, start, end] we last wrote to / saw in that calendar; `mailbox` = the address it was written to. An event differing from its own `event_time` was moved by its owner; equal to it while the meeting differs = our push failed → re-push, never a revert. Any new code writing an entry must keep both. An event equal to the placeholder 09:00–10:00 we wrote is not a move, so hourless meetings stay hourless (a meeting with a start only gets the event's default end).
- **`MeetingRow.performSave` sends date/hours only when they differ from what the server holds** (`serverTimesRef`, like status/advisors): a stale row saving another field would otherwise move the meeting back for everyone. Never send them on every autosave.
- **`meeting_moved` notifications** (`ref_id` = meeting): always on, collapsed within 15 min, also sent by `PUT /meetings/{id}`; `Sidebar` pops each version for 30 s per browser, even on first load and across pages. Not sent for past dates or while the creator is still filling a new meeting (15 min).

### Two meetings / two call records of one conversation (2026-11-24, school 460030)
- **"זו אותה פגישה?" (`backend/meeting_overlaps.py`):** create/PUT of a meeting return `overlapping_meetings` (`OverlappingMeetingModal`, held in `MeetingsTable` — every surface) when its date/hours changed or it was just marked completed, and the school has another live meeting that overlaps it, or whose times are unknown (neither hours nor calls). Hours AND calls span are both compared; hours 09:00–10:00 echoed from Outlook into a meeting saved without hours (`without_placeholder_hours`, read from `meeting_activity`) count as no hours. Not between explicit tichon/chativa, nor for a pair in `meetings.separate_from_ids` (written only by `confirm-separate`). `POST .../merge-into/{target}` moves advisors, notes, offline work, calls and request answers to the existing meeting and removes the new one (`_remove_meeting`, shared with delete); locked by `merge:{school}:{date}`; it fills only what the target lacks (hours, participants, completed); refused when the new one has files, a sent file request, a summary, or came from a booking link. The merged row is set `cancelled` inside the lock so a mutual merge can never remove both. Not covered: Excel import, school booking links, times changed from Outlook.
- **A call doesn't wander (`_attribute_calls_to_meetings`):** live meetings, then those with the call's advisor (either side) as performing advisor, then stage, then time; when hours can't decide, the stored link stays. Deleting a meeting moves its calls to another live meeting of that day (`_rehome_call_links`).
- **Counted once per school (`backend/call_conversations.py`):** an internal call is two provider records with swapped sides, differing by up to ~1 s (`is_mirror`, 5 s tolerance — never exact equality); a conference = overlapping calls sharing one of our users → union of the time, not the sum. Used by `_recompute_meeting_aggregates`, `actual-detail` and `collapse_school_calls` (school tab: `mirror_call_ids`, `counted_seconds`). Any new sum of a school's calls must use `counted_seconds`. Each side may still link the call; user views (אזור אישי, ביצועים, ניהול → שיחות) keep both records. Links saved before `own_key` count as before until re-synced.

### Performing advisors — an advisor only joins or leaves, never edits the list
`PUT /meetings/{id}` never writes `advisor_ids` for an advisor-role caller (it used to coerce them to `[self]`, which on any autosave after "הצטרף כיועץ מבצע" removed the other advisor and deleted their Outlook event — 2026-11-23). An advisor adds themselves via `POST .../join` and removes themselves via `POST .../leave` (409 `last_advisor` when they are the only one: a meeting is never left without a performing advisor). For owner/manager, `advisor_ids` is written only when sent, and `MeetingRow.performSave` sends it only when the user changed the advisors, so a stale row can't drop someone who joined meanwhile. Guarded by `backend/tests/security/test_meeting_advisor_membership.py`.

### Offline work ("עבודה עצמאית") is reported once and split around the calls (`backend/offline_work_split.py`, 2026-12-18)
- `meetings.offline_work_blocks` = what the user reported (source of truth). `meetings.offline_work_entries` = what is counted: legacy entries (no `block_id`, untouched until edited) + each block's parts left outside the meeting's calls in which one of the block's `user_ids` was a side (`advisor_id` / `counterpart_user_id`). Every reader (totals, auto-completion, rounds, performance RPC, exports) reads the entries, so call minutes are never counted twice — never sum blocks.
- Re-split at the end of `_recompute_meeting_aggregates` (every change to a meeting's calls ends there) and by the `offline-work` endpoints, all under `booking_locks([f"offline:{meeting}"])`. **Any new path that writes offline work or changes a meeting's call links must go through `_write_offline_work` / `_recompute_meeting_aggregates`.** PATCH/DELETE with a part's id act on its whole block; editing a legacy entry turns it into a block.
- **"סוג" of a report (`kind`, 2026-12-20):** `offline_work_split.KINDS` = offline | whatsapp | zoom | anydesk | other (frontend `meetings/offlineKinds.js` — keep in sync), on the block and copied to every part (`SEGMENT_FIELDS`). A label only — every kind counts exactly like offline work. Required in the UI ("+ הוסף עדכון"); optional on the server for old tabs; missing = "offline" (old reports, the end-of-meeting popup).
- **"רק השורה הזו" (`scope=part`, 2026-12-20):** editing/deleting one row of a span split into 2+ rows asks first (`MeetingActualDetail` `EditScopeModal` / `DeleteOfflineBlockModal`). Delete = a hole in the block (`blocks[].holes` `[[start,end]]`, cut like a call by `split_block`, so later calls still re-split the rest); edit = a hole + a new block of its own with the new values. A block left with no row (calls counted) is removed (`_cut_keeps_rows`), never shown as "covered". An edited row's new hours are also cut from its old span (never counted in both), and the popup's span skips time the caller already reported on the meeting (`_add_offline_block(skip_own_reported=True)`; nothing left = nothing added). `scope` defaults to `block` (old tabs). A part id that no longer exists → 409.
- **One minute is reported once per user (2026-12-20):** add / edit (hours or users only — a notes edit is never refused) / the end-of-meeting popup refuse a span overlapping any report of a user of it — in this meeting or any meeting of the org that day (any school / district / ownership) — with 409 `offline_overlap` (`_require_no_offline_overlap`; pure rule `offline_work_split.first_overlap` over `reported_spans` = a block minus its holes, calls NOT removed — the user reported that time). Touching spans are fine; another user's report never blocks. UI: `meetings/OfflineOverlapModal.jsx` ("הזמן הזה כבר דווח", read-only, the draft stays). The popup checks before changing the status; time already reported on the same meeting is still just left out of its span.

### End-of-meeting popup "עדכון סטטוס פגישה" (`backend/meeting_end_prompts.py`, 2026-12-20)
- **Decided server-side** (`GET /schools/meetings/end-prompts/due`, polled by the Sidebar every minute; independent of the "תזכורת לפני פגישה" preference): each performing advisor (`meetings.advisor_ids`) is asked separately. State per meeting + user in `meeting_end_prompts` (service_role only, deny-all RLS; `meeting_key` = date|start|end, a moved meeting is asked again); "shown" snoozes 30 min so other tabs don't repeat it.
- **Owner settings** (ניהול → פגישות → "אוטומציות", `organizations.end_prompt_*`; **NULL = exactly the old behavior**): `scope` scheduled|always (also a completed meeting until the advisor reported offline work), `delay_minutes` 0/15/30/60 (NULL = 60 with auto-completion on, else 0), `mode` times|offline, `dismiss` allow|until_answered (✕ = "אחר כך"; back after 30 min, up to 7 days, only meetings ended after `end_prompt_since`, set when it is turned on — never a flood of the past week). Without until_answered a popup is shown for 2 hours after it is due, once.
- **mode=offline:** the planned hours never change — `POST /schools/{sid}/meetings/{mid}/end-report` `{kind: yes|other_time|calls_only}` adds the caller's own offline span (`_add_offline_block`, note "דווח מחלונית סוף פגישה" + optional details) and completes a still-scheduled meeting via `_apply_meeting_patch` (source `status_popup`). "רק השיחות שזוהו" (calls_only) adds nothing; it is always offered (the count is re-read on "זמן שונה" via `GET /schools/meetings/{id}/end-prompt/calls`). **Decided 2026-12-20:** with no call of the caller linked yet the meeting is NOT completed — the answer is stored as `calls_pending` and the first linked call where the caller is a side completes it (`_complete_meetings_waiting_for_calls`, at the end of `_recompute_meeting_aggregates`; whatever the org's auto-completion setting or the call's length, never when `auto_complete_blocked`). If no call ever comes it stays "נקבעה" for the daily overdue alert — which runs only when that automation is on, so the automations window warns when it is off (decided: a warning, not a forced popup). mode=times keeps the old PATCH of status + hours. A manager's manual status reminder opens the same popup with the org's mode — fetched by the Sidebar only after the due endpoint returned the mode (`mode: null` on failure = held until the next poll), never gated by the pre-meeting reminder preference. `end-report` writes the status before the offline span, so a retry after a failure in between never reports the span twice.

### Meeting notes live in `meeting_notes` only — `meetings.notes` is a legacy column shown nowhere
The notes window (📝, `MeetingNotesWindow.jsx`) reads only `meeting_notes` (one row per note; `author_id` NULL = no author, shown as "—"). `meetings.notes` is read only by the admin Excel export and the Outlook event body. **Any new path that saves a note a user should see must insert into `meeting_notes`** (and log `note_added`), never write `meetings.notes`. The meeting import writes both: `meetings.notes` (export) + a no-author `meeting_notes` row (`_import_meeting_notes`). Booking links still write a system marker ("נקבע ע\"י בית הספר דרך קישור…") to `meetings.notes` on purpose. Backfills: 2026-09-10 (7,517 imported notes) and 2026-11-20 (477 imported notes made after it + 4 old status-popup notes, with their real author and time).

### "✉ שלח מייל" — a meeting note emailed from the author's own mailbox (`note_emails.py`, `routers/note_emails_router.py`, 2026-12-20)
- **Only through Graph** (`graph_client.send_mail_as_advisor`, now with a `to` list + `cc_emails`) from the caller's mailbox (`_resolve_advisor_email`), saved in their Outlook "Sent Items" — **never Resend** (decided: the school must see it from the advisor). Shown only when the org has the org-level Microsoft connection (`get_org_mailbox_capability`; a personal connection has no Mail.Send). Only the note's author may draft / attach / send (403 otherwise). Counts in the org's Outlook daily cap.
- **`meeting_note_emails`** (service_role only, deny-all RLS): `status` draft|sending|sent (one `draft` per note + author — partial unique index), recipients `[{email,name,label,kind contact|user|free}]`, `body_html` (sanitized), `attachments` `[{key, filename, size}]` in `check-files/note-emails/{org}/{row}/…`. Send claims draft→sending; a refused send goes back to `draft` with `error` (422 `{code, message}`) — nothing typed is lost. `/maintenance/daily-cleanup` removes only EMPTY drafts untouched 30 days (no recipient/subject/text) — a written draft is never removed by itself.
- **Attachments ≤ 2.8MB together** (`MAX_ATTACHMENTS_BYTES`): sendMail takes the whole message (base64) in one ≤4MB request; bigger files need an upload session = `Mail.ReadWrite`, which the app registration does NOT have (checked 2026-12-20: Mail.Read + Mail.Send only). Executables refused (`ALLOWED_EXTENSIONS`).
- **Subject default** uses the school's OFFICIAL name (school-facing). Recipients: the card's contacts per `calls_router._visible_contact_rows` (+ `extra_contacts`; a district/ownership card only those), no-email ones listed but not pickable; org users; any typed address (validated both sides).
- **Bounces:** `run_bounce_checks` in the 5-minute `tasks-recompute-progress` cron, 10–60 min after sending, via `find_bounce_for_subject` (Mail.Read) → `bounced` + bell `note_email_bounced` to the author; matched by subject, so another send of the same subject by that author within the hour → `unknown`.
- **Also from a card's "אנשי קשר" (2026-12-21):** ✉ next to the section's expand button (`SchoolEmailButton.jsx` — `SchoolPage` both modes, `ClientPage` `ContactsSection`; only with the org connection = `showCalendarColumn`). Same table with `context='school'` (`meeting_id`/`note_id` NULL; `context` default `'note'`), an empty email, **any number of drafts** per user + card (list "טיוטות שמורות" → open / delete / "+ מייל חדש"). Endpoints `/schools/{id}/school-email/{options,drafts,drafts/{id},attachments,send}` + `GET /schools/{id}/emails/{id}` (any sent email of the card); anyone with access to the card may send; drafts are the author's only (404 otherwise). Both contexts share `_claim_and_send` / `_attach` / `_detach` in the router.
- **Every sent email (card or note) is logged in the card's "תיעוד פעולות"**: `school_activity` action `email_sent`, `changes.email.to = {email_id, subject, sender_email, to, cc, attachments, origin card|note, meeting_id}` (source = `X-Client-Surface`); `GET /schools/{id}/activity` adds `bounced`; `SchoolActivityModal` card + "הצג את המייל" + category "מיילים"; not an "עודכן לאחרונה". A note email is also logged in `meeting_activity` (`note_emailed`). A card email's bounce notification links to `/school/{id}?tab=info`.
- UI: `MeetingNotesWindow` (footer "✉ שלח מייל" saves the note first; ✉ on a saved note; "✉ נשלח ל…" / "⚠ לא נמסר" / "📝 טיוטת מייל" lines from `GET …/notes` → `note_email`), `NoteEmailComposer.jsx` + `NoteEmailContext` (app-wide, minimizable), `RecipientChipsInput.jsx`. Logged as `meeting_activity` `note_emailed`. Tests: `tests/security/test_note_emails.py`.
- **Mail providers (`backend/mail_providers.py`, 2026-12-25):** everything that depends on the org's mail integration — sending, `prepare_body`, limits, `daily_quota_ok`, `find_bounce`, error wording, `signature_source` — goes through `mail_providers.for_org(org_id)` (today only `MicrosoftProvider`; Gmail later = one more class + its branch in `get_org_mailbox_capability`). The note/card email never calls `graph_client` directly. `meeting_note_emails.provider` = who sent it (the bounce check uses it; NULL = microsoft). What is the same for every provider stays shared in `note_emails.email_body_html` → `tasks_router._RichEmailRewriter`: a highlight (`<mark>`) goes out as `<span style="background-color:#hex">` and `rgb()` colours as hex — the RECIPIENT's Outlook drops `<mark>` whatever sent it (2026-12-25, גפני שלו: the yellow highlight vanished); task emails get the same.
- **Subject template:** default `סיכום פגישת {meeting_type} {meeting_date} - {school_name} {school_symbol}` (`note_emails.DEFAULT_SUBJECT_TEMPLATE`), or the user's own `profiles.email_subject_template` (tags `meeting_type|meeting_date|school_name|school_symbol|city|sender_name`; `render_subject` drops an empty tag with its separator). Mirrored by `constants/emailSubject.js` — keep in sync. `school_name` = the OFFICIAL name.
- **Signature + text templates (the user's own, `/personal/email-settings`, `/personal/email-templates`; אזור אישי → "מייל" + `EmailSettingsDialog` from the window, `components/meetings/EmailSettings.jsx`):** Microsoft Graph has no API for Outlook signatures (Microsoft: no plans), so `signature_source = "app"` = `profiles.email_signature_html` (sanitized) + `email_signature_auto`; added to a NEW email only (never to a draft / restored backup) as `<div data-type="signature">` (`emailSignature.js` TipTap node) that the "חתימה" checkbox removes / restores; the rewriter gives it its top line. `user_email_templates` (service_role only, deny-all RLS, ≤50 per user) are inserted at the cursor ("תבניות ▾" — hovering a row shows the whole template above the list; written / edited / deleted only in "ניהול תבניות").
- **HARD RULE (decided 2026-12-25) — one composer for every email a user writes from their own mailbox:** any new place that lets a user write and send an email through the org's mail integration MUST open `NoteEmailComposer` (a new `context` in `NoteEmailContext`, like "note" / "school") and send through `mail_providers` — never a separate composer or a direct `graph_client` call. That is what gives it the user's signature, text templates, drafts, attachments, bounce check and the "תיעוד פעולות" log, and any future provider (Gmail). A context with a meeting also gets the subject template. Automated sends (task messages on `email_outlook`, booking emails) are not "written by the user" and are outside this rule.

### Meeting status "בוטלה ונבדקה" (`cancelled_reviewed`) = "בוטלה" in every respect
Added 2026-11-16 so managers can mark a cancellation whose cause they looked into; only the label differs. Calendars treat it exactly like `cancelled` (free, attendees cleared, subject "[בוטלה]" — `meeting_labels.calendar_status_label`). Everything else already counts only `scheduled`/`completed`. **Any "is this meeting cancelled" check must use `meeting_labels.is_cancelled_like`, never `== "cancelled"` / `in ("cancelled", "postponed")`.** Guarded by `backend/tests/test_cancelled_reviewed_status.py`.

**Daily "בוטלה — טרם נבדקה" alerts (`backend/cancel_review_alerts.py`)** — opt-in per org, owner only (`organizations.cancel_review_alerts_enabled` default false + `cancel_review_alert_recipient_ids`; `GET/PUT /schools/meetings/cancel-review-alerts`; UI `CancelReviewAlertsSettings.jsx` in the owner's notification settings). Runs inside the 5-minute `tasks-recompute-progress` cron, no job of its own. New cancellations are found **only in `meeting_activity`** (status changed to `cancelled`, or created as `cancelled`; sources `import`/`import_remap` excluded) after `organizations.cancel_review_scan_after` — set to "now" when the feature is turned on, so older cancellations never flood in. `meeting_cancel_review_alerts` (service_role only, deny-all RLS; `meeting_id` unique, **no FK on purpose** so a deleted meeting still resolves): at most one alert per meeting per Israel day (`last_alerted_on`), first vs. reminder wording by `alerts_sent`; a meeting that left `cancelled` (or was deleted) is resolved and its `meeting_cancel_review` notifications are marked read for everyone. Sent only Sun–Thu 08:00–20:00, Fri 08:00–15:00. A new path that cancels meetings is covered automatically as long as it logs to `meeting_activity` (already mandatory).

### "תזכורת יומית למילוי שעון נוכחות" (`backend/attendance_reminders.py`, 2026-12-24)
- **Settings (owner only, ניהול → הגדרות, `AttendanceReminderSettingsSection.jsx`, `GET/PUT /org-settings/attendance-reminder`):** `organizations.attendance_reminder_enabled` (**default ON for every org, existing ones turned on 2026-12-25**) + `attendance_reminder_hour` (window start 7–19, NULL = 8) + `attendance_reminder_audience` `{mode: all|roles|users, roles, user_ids}` (ids cleaned to the org; NULL = `DEFAULT_AUDIENCE` advisors + managers — the roles with the attendance tab). Turning it off → `close_pending`.
- **Per user off (2026-12-25):** `profiles.notification_preferences.notify_attendance_reminder = false` (missing = on; `opted_out`, applied in `recipients`) — set by the popup's "אל תזכירו לי יותר" (an inline confirmation that says where to turn it back on; it stops the final month-end reminder too), turned back on in התראות → "התאמה אישית" (`SettingsModal`, all roles) or the "שעון נוכחות" tab's "🔕 … הדלק שוב" (shown only while off). Saved by `PATCH /schools/users/me/notification-preferences`; turning off also closes the user's pending popup + bell alert (`close_for_user`).
- **Which days — one rule, `missing_days` over `month_range(reminder_month(today))`** (cron AND `GET /attendance/my/missing?month=`, mirrored by `attendanceConstants.isDayFilled`): on most days the 1st of the current Israel month up to yesterday (never today). **On the user's FIRST WORKING DAY of the month (`first_working_day` — the 1st, or Sunday the 3rd when the 1st is a Friday) — the WHOLE previous month, its final reminder before payroll (decided 2026-12-24):** worded "תזכורת אחרונה" (`final` in the notification data, `/my/missing` and the popup's red banner); after that day an ended month is never asked about again (`popup_due` reads only alerts sent this month; `valid_month` serves only the current/previous month). Working days of the user (`work_hours.advisor_week` — own week, else the org's, else Sun–Thu; blocked dates are NOT skipped), from the user's join date (`profiles.created_at`, `joined_on` — a user added mid-month is never asked about earlier days), not filled (any saved type; work_home/field need start + end). A locked month → nothing.
- **When:** inside the 5-minute `tasks-recompute-progress` cron, in the chosen hour — a missed hour is caught up on the first 10 minutes of each later hour until 20:00 (`_send_window_open`; users already alerted today are skipped before any query of their data) — only on a working day of the user (the final reminder too); `attendance_reminder_alerts` (UNIQUE org+user+date, `month` = the month asked about, service_role only, deny-all RLS) = claim + popup state. **Everything is per (user, month)** — last month's final reminder and this month's reminders live side by side: a new alert marks read only older ones of its own month (and of months older than last month — `neq("data->>month", prev)`), clearing (`_clear`, first 10 minutes of each hour) closes only the month that was filled, so a final reminder is never hidden by the new month's reminder. Bell type `attendance_missing_daily` (`data.month`, `data.final`).
- **Popup:** rides on the overdue-meetings poll (`popup-due?include_attendance=true`, sent on load and every 5th poll → `attendance_popup_due` + `attendance_popup_months`, oldest first; `popup-shown {kind: "attendance"}`) → one `AttendanceMissingPopup` per month (queue items `attendance:YYYY-MM` — a final reminder missed by an absent user opens the next day before the new month's) → `AttendanceMissingPanel` (also the bell row): `AttendanceTable` rows of the listed days only, fixed while open (filled ✓). Saving goes through `useMyAttendance` (shared with `PersonalAttendanceTab`).

### "פגישות שהתאריך שלהן עבר" — overdue status alerts (`backend/overdue_status_alerts.py`)
Fourth row of the admin meetings tab's "אוטומציות" modal (same permission, `_require_can_edit_automations`). Off by default.
- **Which meetings:** `status='scheduled'`, `academic_year = DEFAULT_ACADEMIC_YEAR`, `meeting_date` before today (Israel; today is left to auto-completion), school not deleted/pending_deletion (entity and directory cards included).
### "תקלות" — automatic error reports to support (`backend/error_reports.py`, `routers/support_errors_router.py`, `frontend/src/lib/errorReporter.js`, 2026-12-31)
- **Only real faults are reported, never a business answer:** a server crash (`main.global_exception_handler` → `_record_server_crash`), a browser crash (`RouteErrorScreen` → `reportCrash`), a request that failed for good — 5xx / no answer, AFTER `main.jsx`'s retries, never 401/4xx, a timeout only right after a user action (`reportHttpFailure`), a code error of our bundle (`window.onerror` / `unhandledrejection`, extensions and third-party scripts skipped), a check that failed (`_process`'s `except Exception`, and a `ValueError` only without Hebrew — Hebrew = a message about the user's files) or was cut off (`_interrupt_if_stale`). `SchoolPage.watchRun` mirrors the same rule.
- **One report per failure, from both sides:** every request gets `X-Request-Id` (middleware `_request_id`; exposed via CORS; the crash 503 body has `request_id`). A server-side report with a correlation key (`req:<id>` / `run:<id>`) waits `BROWSER_WAIT_SECONDS` before emailing, so the browser's side (console, actions, screenshot) merges into it first (`record` → `_merge`; never into another org's/user's report). `auth.get_current_user` sets `request.state.error_user` for the crash report.
- **Email (Gmail, never Resend):** first report of a group (`error_groups.fingerprint` — ids/numbers/build hashes normalized; `error_group_touch` RPC is atomic) or the first after "טופלה" → immediately (`flush`, claimed pending→sent); repeats → one hourly summary (`run_periodic`, in the 5-minute `tasks-recompute-progress` cron, which also retries a pending email a dead worker left); `DAILY_EMAIL_CAP` (150) a day, then summaries only. The user's description (`POST /support-errors/{id}/note`, own report only) = a second email with their files. Superadmins get `error_report` bell notifications.
- **Tables** `error_groups` + `error_reports` (service_role only, deny-all RLS, client roles revoked); files in `check-files/error-reports/{report}/…`; 90 days (`cleanup_old` in daily-cleanup). Secrets are redacted on both sides (`redact`).
- **The popup** (`ErrorReportPopup.jsx`, host in `AppLayout`) opens only for an error the user saw (`user_visible` = within 10 s of a click/keypress, or a crash/check failure), at most once per 10 minutes, and never when `notification_preferences.show_error_popup === false` (decided by the server in the `/report` answer; "אל תציגו לי את החלון הזה יותר" sets it, התראות → התאמה אישית turns it back on). Reports still go out either way.
- **Superadmin screen:** ניהול מערכת → "תקלות" (`SupportErrorsPanel.jsx`; `?tab=errors&report=<id>` = the email's link). "טופלה" notifies (`error_resolved`) users who saw it in the last 14 days.
- **Tests:** `tests/conftest.py` fakes `record_and_schedule` / `_send` / the background senders for every test (a test that crashes an endpoint must never email support); only `@pytest.mark.real_error_reports` tests store reports, and they still fake the send. Any new background job that can fail silently should call `error_reports.record_and_schedule` (`source="server"`) too.

- **Who (`recipients_for`):** the meeting's advisors still in the org → else `created_by` (still in the org) → else owners + managers.
- **When:** `organizations.overdue_status_alert_days` (0=Sunday…6=Saturday, default Sun–Thu) × `overdue_status_alert_hours` (window start hours 7–19, default [8]); run inside the 5-minute `tasks-recompute-progress` cron, no job of its own.
- **Manager summary (optional):** `overdue_summary_enabled` + `overdue_summary_recipient_ids` (owners/managers only, cleaned server-side) + `overdue_summary_frequency` daily|weekly + `overdue_summary_weekday` + `overdue_summary_hour`.
- **`meeting_overdue_status_alerts`** (service_role only, deny-all RLS; `UNIQUE(org_id, user_id, alert_date, hour, kind)`, kind `personal`|`summary`) is both the claim (upsert ignore-duplicates — two overlapping cron runs never alert twice; a failed notification insert deletes the claim) and the popup state (`popup_shown_at`).
- **Bell:** notification types `meeting_overdue_status` / `meeting_overdue_summary`; a new window marks the user's older one read (one in the bell), and each run marks read the alerts of users whose list emptied. The Sidebar polls only `GET /schools/meetings/overdue-status/popup-due` every 60 s (one small query, never raises); the list itself is read live when a popup / bell row opens (`GET .../overdue-status/my`; `GET .../overdue-status/by-user` for the summary — **not** `/summary`, that path belongs to `meeting_summary_router`).
- **Popup:** opens once per pending alert (any device) — the Sidebar posts `popup-shown` before opening it; a user not logged in during a window gets one popup with the current list on the next login (alerts older than 7 days are ignored).
- **Status update:** `PATCH /schools/meetings/overdue-status/{meeting_id}` — the meeting's recipients (incl. the creator of a meeting with no advisor, whom the regular PATCH refuses) or owners/managers; goes through `_apply_auto_complete_block` + `_apply_meeting_patch` with `source="overdue_alert"`, so the activity log, Outlook sync and cancel-review alerts work as usual. 409 `already_updated` if it's no longer scheduled. The optional note becomes a `meeting_notes` entry (the 📝 window) — not `meetings.notes`, which is no longer shown anywhere. Turning the automation (or the summary) off closes its pending popups and bell alerts (`close_pending`).

### A contact's email left the card while still invited (`backend/contact_change_meetings.py`, 2026-12-21)
A meeting participant is a snapshot of the contact (`meetings.participants`), so a replaced principal kept getting the reminder + Outlook invite (school 541268). BEFORE a contact save, `POST /schools/{id}/meetings/contact-change-preview {changes}` (writes nothing; `contact_change_meetings.preview`, stage never taken from the draft) lists open (`scheduled`/`postponed`) meetings from today on that still invite an email the save takes off the card (`card_emails` = the card's visible rows per `_visible_contact_rows` + `extra_contacts`; an email that moved to another contact doesn't count). `ContactChangeMeetingsModal` asks per meeting: keep / remove / replace with the role's new contact, or "ביטול שינויים" (nothing saved, back to editing; an approval stays pending). After the save, `POST /schools/{id}/meetings/contact-change-decisions` applies the answers (replacement read from the saved card server-side; written via `_apply_meeting_patch`, source `contact_change`). Wired in SchoolPage `saveEdit`, ClientPage contacts and NotificationsPage `handleReview` (helpers `previewContactChange` / `applyContactChangeDecisions`); a failed preview never blocks the save. **Any new path that changes contact emails should call the preview first and show the window.** `MeetingRow` re-syncs `participants` from the server while the row has no unsaved participant change — a PUT always sends them.

### Meeting Reminders — automations vs. the per-meeting toggle (HARD RULE)

There are two org-level meeting automations (`organizations.meeting_reminders_enabled`, `organizations.secretary_upload_request_enabled`) and one per-meeting flag (`meetings.reminder_enabled`, the "תזכורת" ON/OFF toggle in `MeetingRow`). Their roles are **not symmetric**:

- **`meeting_reminders_enabled` (automation 1) — creation-time default ONLY.** It is read solely by `create_meeting` / `update_meeting` (via `_org_reminders_default_on` + `_reminder_eligible`) to decide the initial state of a new meeting's `reminder_enabled` toggle: ON only when the org flag is on AND the meeting has ≥1 participant AND its date is strictly in the future (Asia/Jerusalem). `update_meeting` flips a still-off toggle ON the first time a meeting becomes eligible (gains its first participant or a future date), unless the user already turned it off. **It is NOT consulted in `send_due_reminders`** — do not re-add a send-time check on it.
- **`meetings.reminder_enabled` (per-meeting toggle) — the single source of truth at send time** for whether regular participants get the day-before reminder.
- **`secretary_upload_request_enabled` (automation 2) — an independent live send-time switch.** In `send_due_reminders` it sends the secretary/finance file-upload-request email for a גפן/מחוז meeting **even when `reminder_enabled` is off**. When it is off but the toggle is on, that contact falls back to the plain reminder.
- The cron query in `send_due_reminders` intentionally does **not** filter on `reminder_enabled` (automation 2 must reach meetings whose toggle is off). It is still bounded to `status = 'scheduled'` + the one/three due dates + today — not a full-table scan.
- Creation paths must send **no** `reminder_enabled` in the POST body (let the backend compute it). The Excel import path (`commit_meeting_import`, future-mode rows) computes it the same way (`_org_reminders_default_on` + `_reminder_eligible`), but **scoped exclusively to role-matched participants** — `data_ctx["resolved_participants"]`, resolved from the school's own verified contact fields via the "תפקיד/י משתתפים" import column (see `meeting_labels.resolve_participant_role_token`) — **never** to the free-text `participant_name`/`participant_phone`/`participant_email` import columns. A typo in a spreadsheet email column must never be able to silently email a reminder to the wrong address, with no one reviewing each of potentially hundreds of imported rows the way a single manual creation is naturally reviewed — this is why free-text-only participants still force `reminder_enabled=false`, even when the org automation is on. Past-mode import rows always stay `reminder_enabled=false` (a documentation record of something already past never needs a day-before reminder). Do not widen this to free-text participants without the user explicitly re-accepting that risk.
- **`reminder_enabled` is never written from the `PUT /meetings/{id}` body** (only turned ON via the auto-enable transition, or an explicit `body.reminder_enabled is True`). Every field autosave carries the row's current toggle value, so a PUT that races the server-side auto-enable would wipe it. The `MeetingRow` toggle (and the "last participant removed" auto-clear) write through **`PATCH /schools/{sid}/meetings/{mid}` with `{reminder_enabled}`** — that PATCH is the only path that can turn a reminder off. Do not "simplify" this back into the PUT.

---

## Deployment

### Default Behavior
All changes apply **locally only**. Do NOT push to GitHub or Render unless the user says: "עדכן באתר", "deploy", "תפרוס", "תדחוף ל-Render".

### dev-log.md — Change Tracking
After every set of changes, append an entry to `dev-log.md`:
```
## YYYY-MM-DD — <short title>
- bullet describing change 1
```
This file is the single source of truth for what will be deployed next.

### Pre-Deployment Flow (MUST follow every time)
1. Read `dev-log.md`
2. **Check whether this deployment needs the cross-org security test suite — see "Cross-Org Security Test Suite (MANDATORY)" below. If yes, run it now and report the result before continuing.**
2a. **Classify the deployment as "safe during work hours" or "evening only"** (see "Deploying During Work Hours" below) and tell the user which, with the reason.
3. Present pending changes to user as Hebrew bullet-point summary
4. Ask: **"האם להעלות את כל העדכונים הללו לאתר?"**
5. **Wait for explicit approval**
6. Only after approval: run Deployment Steps
7. After successful push to `main`: clear `dev-log.md` (leave only `# Dev Log`)

### Deploying During Work Hours
A deploy swaps the backend instance and the frontend build while advisors are working. What keeps that invisible — don't remove any of it:
- **Backend shutdown:** the live service `gefen-kesafim-api` is **not Blueprint-managed — `render.yaml` is NOT applied**; its settings live in the Render dashboard (checked 2026-11-13). Start command there: `uvicorn main:app --host 0.0.0.0 --port $PORT` (single process; on SIGTERM uvicorn waits for in-flight requests and their BackgroundTasks until Render's shutdown delay, default 30 s, kills it — that delay isn't editable in the dashboard). Health Check Path is set to `/health` in the dashboard (traffic moves only to a ready instance). Nothing slow may run on startup — the old startup cleanups now run from `POST /maintenance/daily-cleanup` (`.github/workflows/daily-cleanup.yml`).
- **Interrupted checks:** `/analyze/upload` and `/add-file` store the source files in Storage *before* starting `_process`, and record `_rerun` (preserved by `_update_run`, like `_school_ctx`). Every `_update_run` stamps `run_states.updated_at`; a run still `processing`/`saving` after 10 minutes is settled by `_interrupt_if_stale` (`done` if it has `saved_log_id`, else `interrupted`) — on the next poll, or by `POST /analyze/sweep-interrupted-runs` (pg_cron `analyze-sweep-interrupted-runs`, every 10 min), which also retries a background meeting check once and then notifies the advisor. `POST /analyze/rerun/{run_id}` re-runs an interrupted run ("הרץ שוב" in `SchoolPage.jsx`).
- **Frontend:** `main.jsx` retries (1s/2s/4s) reads on any 502/503/504/no response, and PUT/PATCH/DELETE only when the request never reached the app (no response, or a non-JSON gateway page) — our own JSON 503 on a write means the handler ran part-way, so re-sending could repeat side effects. A POST is retried only with `config.retryable = true`. `vite.config.js` writes `dist/version.json`; `NewVersionBanner` only *offers* a reload — **never auto-reload** (the floating windows survive navigation and may hold unsaved text). Run polling (`pollRun` in `SchoolPage.jsx`) survives ~2 minutes of failed polls. Measured on 661 real checks: p99 28 s, max 110 s — hence the 10-minute stale threshold and the 110 s graceful timeout.
- **No input lost on a failed save:** composers restore the typed text when a save fails. `MeetingRow.performSave` forgets a failed send so the next blur re-sends it, and `saveFailedRef` stops the date/time/status sync effects from copying the parent's post-failure reload over the unsaved edit. Any new save-on-blur field must do the same — never clear the text before the save succeeds.
- **Queues:** `meeting_booking_email_queue` and `org_task_messages` rows are claimed `pending → sending` (`schools_router.claim_queue_row`) before sending; a row left `sending` for 10 minutes goes back to `pending`. Any new queue must claim the same way.

**Evening only** (or split into two deploys) when a change:
- drops or renames a column, table or API field that the currently-deployed code or open browser tabs still use (**expand/contract:** add the new thing → deploy → remove the old thing in a later deploy, at least a day after);
- makes a new request field *required* (a tab loaded before the deploy won't send it — make it optional with the old behavior as default, like `status_changed`);
- changes the meaning of an existing stored value.
Everything else (UI, fixes, new optional fields/endpoints, additive migrations run **before** the push) is safe during work hours. Before pushing, optionally check that no check is running right now: `SELECT count(*) FROM run_states WHERE status IN ('processing','saving') AND updated_at > now() - interval '3 minutes';`

**pg_cron job for the sweep** (create once, after the deploy that added the endpoint; check `cron.job` first):
```sql
select cron.schedule('analyze-sweep-interrupted-runs', '*/10 * * * *', $$select net.http_post(url := 'https://gefen-kesafim-api.onrender.com/analyze/sweep-interrupted-runs', headers := jsonb_build_object('Content-Type','application/json','X-Cron-Secret', (select decrypted_secret from vault.decrypted_secrets where name='cron_secret')), body := '{}'::jsonb, timeout_milliseconds := 120000);$$);
```

### Render Setup
- Platform: Render.com — watches `main` branch (auto-deploy on push)
- Remote: `https://github.com/Tomer2212/gefen-kesafim.git`

### Deployment Steps
```
1. git add <changed files>
2. git commit -m "descriptive message"
3. git push origin dev
4. git checkout main
5. git merge dev -m "Merge dev: <same message>"
6. git push origin main
7. git checkout dev
```

---

## Accessibility Standards (WCAG 2.1 AA / ת"י 5568)

Every new component or page must comply from the start.

| Area | Requirement |
|------|-------------|
| **Forms** | Every `<input>`, `<textarea>`, `<select>` must have a `<label>` with matching `htmlFor`/`id` |
| **Buttons** | Icon-only buttons must have `aria-label` |
| **SVGs** | Decorative → `aria-hidden="true"`. Meaningful → `aria-label` or `<title>` |
| **Tables** | All `<th>` must have `scope="col"` or `scope="row"` |
| **Modals** | `role="dialog" aria-modal="true" aria-labelledby` + `useFocusTrap` hook |
| **Errors** | Wrapping element must have `role="alert"` |
| **Loading** | `role="status"` + `aria-label`; spinner gets `aria-hidden="true"` |

### useFocusTrap usage
```jsx
import { useFocusTrap } from "../hooks/useFocusTrap";
function MyModal({ onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 ...">
      <div ref={ref} role="dialog" aria-modal="true"
           aria-labelledby="modal-title" onKeyDown={handleKeyDown}>
        <h2 id="modal-title">...</h2>
      </div>
    </div>
  );
}
```

### Mandatory before every build/PR
- [ ] All form fields have `htmlFor`/`id` pairs
- [ ] All icon-only buttons have `aria-label`
- [ ] All decorative SVGs have `aria-hidden="true"`
- [ ] Any new modal uses `useFocusTrap` + `role="dialog" aria-modal="true"`
- [ ] Error states use `role="alert"`
- [ ] Loading states use `role="status"` + `aria-label`
- [ ] `npx vite build` passes with 0 errors

---

## School Card Structural Sync Rule (MANDATORY)

The "school card" — a school's fields, contact table, and related sections (ליווי, etc.) — is rendered/edited in **multiple separate places** in the codebase, each with its own independent JSX and state, not a single shared component:

1. **`SchoolPage.jsx`** — the school detail page. Has both a **display mode** (read-only 3-column grid + contact table + ליווי section) and an **edit mode** (same layout, editable), for an *existing* school.
2. **`AdminPage.jsx`** — inline modal in the "ניהול" schools tab, shared by both "הוספת בית ספר חדש" (add) and "עריכת פרטי בית הספר" (edit) via one code path (`editingSchool` null vs set). Since 2026-11-30 the table has no "ערוך" button (its "פעולות" column was removed), and since 2026-12-22 "+ הוסף בית ספר" opens `AddSchoolMethodChooser` (הוספה מהמאגר / הוספה ידנית → `/school/new` / ייבוא מאקסל + "הורדת תבנית"; the home screen's button opens the same window since 2026-12-25) — so the modal is no longer reached at all; its code (`openNewForm`, `startEdit`) is still there, unused.
3. **`AddSchoolPage.jsx`** — dedicated full-page route (`/school/new`) for adding a single new school.

**MANDATORY:** Whenever a field or section is added/removed/changed in **any one** of these three surfaces — including structural/layout changes to the contact table, or sections like "ליווי" (client status, service type, funding method, order amount, access, per-service-type advisor/allocation/duration) — you MUST ask the user whether to apply the same change to the other surfaces, before implementing. Do not assume; do not silently skip. Since `AddSchoolPage.jsx` in particular has drifted out of sync with `SchoolPage.jsx`'s current structure before, treat "does this belong in the new-school flow too" as a real open question each time (e.g. year-scoped admin data like ליווי may need the school to exist first — the school ID from `POST /schools/` — before it can be saved, which may call for a different flow shape, not just copy-pasted fields).

**Also mandatory:** whenever asked to research or audit "the school card," actively search for *any other* place in the codebase that renders school fields/contacts in a card-like way (e.g. exports, previews, other admin tabs) beyond the three known surfaces above, and report any newly found ones to the user rather than assuming the list above is exhaustive.

---

## Dashboard ↔ Admin Schools Column Sync Rule (MANDATORY)

The home screen (`DashboardPage.jsx`, "עמודות לתצוגה" — `GENERAL_COLUMNS`, `CONTACT_COLUMNS`, etc.) and ניהול → בתי ספר (`AdminPage.jsx`, `ADMIN_*_COLUMNS`) each keep their **own** column lists.

**Rule:** whenever a column is added to (or removed from) **either** screen, before implementing, ask the user whether to add (or remove) it on the other screen too. Never assume, never silently skip.

- **Kept dashboard-only on purpose** (decided 2026-11-15): "יועץ מלווה [כל הסוגים]", check summary columns (בדיקות), goals (יעדים), per-budget "סגירת שנה גפן". Each row there can split per budget/division, which doesn't fit the admin table's one-row-per-school inline/bulk editing.
- **Admin-only by design:** the financial/contract columns in `ADMIN_DATA_COLUMNS` (requested price, hours ordered, rate, payments, contract, receipts, quarterly notes).
- **In the admin table**, a new column is hidden by default (`ADMIN_HIDDEN_BY_DEFAULT_KEYS`). Its header sort/filter is the home screen's `ColumnHeaderFilter`: give it a value in `adminFilterValues` (what the cell shows; labels, not raw codes) and, if it isn't text, an `ADMIN_COLUMN_FMT` entry (int / money / hours / date / textMulti). Also decide whether it gets inline/bulk edit. A `schools` field saved from the grid must be in `allowed_bulk_fields` of `PUT /schools/bulk-field`. Also add the column to the admin agent's hand-kept mirror in `backend/routers/agent_router.py` (`ADMIN_TEXT_COLUMNS` / `ADMIN_NUMBER_COLUMNS` / `ADMIN_SELECT_COLUMNS` + `ADMIN_COLUMN_LABELS`), or "סוכן ניהול" can't filter by it.
- **Active client ⇒ accompanying advisor:** grid edits of `client_status`, `service_type` and the typed advisor cells go through `missingActiveAdvisorTypes` (same rule as the edit modal's `saveSchool`), including bulk propagation (schools that would break the rule are skipped).
- The contact-column helpers (`principalNames`, `meetingCoordinatorLines`, `gefenFilesResponsibleLines`) live in `frontend/src/components/schoolContactLines.js`, shared by both screens. Don't copy them.

---

## Architecture Invariants (HARD RULES — never break without explicit user approval)

### 1. No In-Memory Run State
**Absolute prohibition** on using global dicts or any server-local memory for run state management.

All run state **must** be persistent and pass exclusively through `_get_run()` and `_update_run()` against the `run_states` table in Supabase. This is what enables multi-worker deployment (4 workers on Render) — if any endpoint reads from a local dict, a request routed to a different worker will return 404.

**Forbidden pattern:**
```python
runs: dict = {}            # ← NEVER add this
runs[run_id] = {...}       # ← NEVER write to local dict
run = runs.get(run_id)     # ← NEVER read from local dict
```

**Required pattern:**
```python
_update_run(run_id, run_data)   # write
run = _get_run(run_id)          # read (always hits Supabase)
```

Both helpers live at the top of `backend/routers/analyze_router.py`.

---

### 2. Immutable Core Logic
**Do NOT touch, modify, or edit any file inside `backend/logic/`** without explicit written approval from the user.

This directory contains the entire mathematical and parsing core:
`file_identifier.py`, `gefen_processor.py`, `kesafim_processor.py`, `payscool_processor.py`, `schoolcash_processor.py`, `reconciler.py`, `excel_exporter.py`, `pdf_exporter.py`, `tikhnun_processor.py`, `tikhnun_exporter.py`, `combined_exporter.py`

Any bug fix or enhancement to parsing/reconciliation logic requires the user to explicitly say: *"you may edit `backend/logic/`"*.

---

### 3. No Ephemeral Disk Usage for Persistent Files
Files uploaded for processing or generated outputs must not rely on Render's ephemeral local disk.

**Rule:**
- **Uploaded source files** → save to `tempfile.mkdtemp()`, upload to Supabase Storage immediately, then clean up in `finally` via `shutil.rmtree()`
- **Generated Excel output** → write to the temp dir, upload to Storage (`excel/{run_id}/...`), serve downloads from Storage via `_get_run(run_id)["excel_storage_key"]`
- **Local disk** is permitted **only** inside `tempfile.mkdtemp()` blocks that are always cleaned up in `finally`

**Required pattern for any new file-processing code:**
```python
run_dir = Path(tempfile.mkdtemp(prefix=f"gefen_{run_id}_"))
try:
    # ... write files to run_dir, process them ...
finally:
    shutil.rmtree(run_dir, ignore_errors=True)
```

---

### 4. Database Changes — Mandatory Checklist
Every new Supabase table requires **all** of the following steps (never skip):

1. `CREATE TABLE public.my_table (...)`
2. `GRANT SELECT, INSERT, UPDATE, DELETE ON public.my_table TO service_role;`
3. If frontend accesses the table directly: `GRANT SELECT [, INSERT, UPDATE, DELETE] ON public.my_table TO authenticated;`
4. `ALTER TABLE public.my_table ENABLE ROW LEVEL SECURITY;`
5. `CREATE POLICY ...` — at minimum one policy per operation type used
6. Verify all three layers: grants, RLS enabled, policies exist (see "Creating New Tables in Supabase" section above)

Skipping step 2 will cause silent 42501 errors from Supabase after October 30, 2026, when default ACL changes take effect.

---

### 5. `get_admin_client()` Must Be Fetched Inside the Retry `try` Block

**Absolute rule:** `db = get_admin_client()` must appear as the first line **inside** the `try` block of every retry loop — never before the loop.

When `reset_admin_client()` is called in the `except` branch of attempt 0, it sets the singleton to `None`. A `db` reference captured *before the loop* still points to the old stale httpx client. Attempt 1 will use the stale client again and fail → both attempts fail → 503.

**Forbidden pattern:**
```python
db = get_admin_client()       # ← captured before the loop
for attempt in range(2):
    try:
        rows = db.table(...)  # attempt 1 fails → reset_admin_client()
                              # attempt 2: SAME stale db reference!
    except Exception as exc:
        if attempt == 0:
            reset_admin_client()  # resets singleton, but `db` is still stale
```

**Required pattern (matches `list_schools`):**
```python
for attempt in range(2):
    try:
        db = get_admin_client()   # ← fresh reference on every attempt
        rows = db.table(...).execute()
        break
    except Exception as exc:
        if attempt == 0:
            logger.warning("... attempt 1 failed: %s — resetting and retrying", exc)
            reset_admin_client()
            time.sleep(0.1)
        else:
            logger.error("... failed after 2 attempts: %s", exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
```

This rule applies to **every** `GET` endpoint in `schools_router.py` and `analyze_router.py`.

---

### 6. Secondary Enrichment Queries Must Be Non-Fatal

**Rule:** Any query that enriches primary data with secondary information (profile names, advisor details, meeting stats, etc.) must be wrapped in its own independent `try/except` block. A transient failure in enrichment must never crash the primary endpoint.

**Forbidden pattern:**
```python
# Main query succeeded and returned logs. Now enriching:
user_ids = [r["run_by"] for r in logs]
p_rows = db.table("profiles").select(...).in_("id", user_ids).execute()  # ← unprotected
```

**Required pattern:**
```python
try:
    db = get_admin_client()
    p_rows = db.table("profiles").select(...).in_("id", user_ids).execute()
    profiles_map = {p["id"]: p for p in (p_rows.data or [])}
    for row in logs:
        row["profiles"] = profiles_map.get(row.get("run_by"))
except Exception as exc:
    logger.warning("profile enrichment failed (non-fatal): %s", exc)
    # Primary data (logs) still returned without profile names
```

Endpoints that follow this pattern: `list_logs`, `list_meetings`, `list_schools` (Q3/Q4).

---

### 7. DB-Level Filtering — No Python-Side Table Scans

**Absolute prohibition:** Never fetch a full table into Python and filter in a loop. This breaks at scale and wastes worker memory.

For advisors (restricted access), the required two-step pattern:

```python
# Step 1: lightweight pre-fetch of the advisor's assigned IDs
assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).execute()
assigned_ids = [r["school_id"] for r in (assigned.data or [])]

# Step 2: DB-side filter via .or_() / .in_()
filters = [
    "restrict_access_to.is.null",
    f'restrict_access_to.cs.["{user["id"]}"]',
]
if assigned_ids:
    filters.append(f"id.in.({','.join(assigned_ids)})")

rows = db.table("schools").select("*").or_(",".join(filters)).execute()
```

This scales to 10,000 schools. Python-side filtering does not.

---

### 8. No `ThreadPoolExecutor` on the Shared Supabase Singleton

**Rule:** Do NOT use `ThreadPoolExecutor` to parallelize Supabase queries inside sync FastAPI endpoints (`def`, not `async def`) that share the singleton `httpx.Client`.

**Why:** The singleton uses http/2 multiplexing. In local dev (single uvicorn worker) and on Render under load, launching a second concurrent connection from `ThreadPoolExecutor` forces a new http/2 handshake. The combined overhead (handshake + query) regularly exceeds the 3s timeout, causing one future to return empty results or fail silently.

**Forbidden pattern:**
```python
with ThreadPoolExecutor(max_workers=2) as pool:
    f1 = pool.submit(lambda: db.table("profiles").select(...).execute())
    f2 = pool.submit(lambda: db.rpc("get_meetings_stats", {...}).execute())
    profiles = f1.result()   # may time out — second http/2 connection
    stats = f2.result()
```

**Required pattern:** run sequentially, each with its own non-fatal try/except:
```python
try:
    p_rows = db.table("profiles").select(...).execute()
except Exception as exc:
    logger.warning("profiles enrichment failed (non-fatal): %s", exc)

try:
    stats_res = db.rpc("get_meetings_stats", {...}).execute()
except Exception as exc:
    logger.warning("meetings stats enrichment failed (non-fatal): %s", exc)
```

---

### 9. Silent Fallback for Non-Critical Polling Endpoints

**Rule:** Endpoints that are polled periodically by the UI for non-critical data (notification counts, sidebar badges, stats) must **never** raise `HTTPException`. On failure they must return a safe empty default.

**Why:** These endpoints fire on every page load and on a timer. A 503 from a notification badge polling request triggers the frontend error handler, potentially disrupting the active user session.

**Forbidden pattern:**
```python
@router.get("/notifications")
def get_notifications(user):
    ...
    raise HTTPException(status_code=503, ...)  # ← breaks the UI on transient failure
```

**Required pattern:**
```python
@router.get("/notifications")
def get_notifications(user):
    for attempt in range(2):
        try:
            db = get_admin_client()
            ...
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_notifications failed after 2 attempts: %s", exc)
                return {"count": 0, "items": []}   # ← silent safe default
```

Endpoints that require this pattern: `get_notifications`, any future stats/badge endpoint.

---

### 10. A Background `_process()` Run Must Handle `pending_identification`

`status == "done"` does **not** mean a check was saved. `_process()` deliberately skips `_save_check_log` while rows await manual classification (`_any_tikhnun_pending`), and only `POST /analyze/classify/{run_id}` (or `/retry-finance`) saves it afterward; `_save_check_log` also swallows its own failures. `SchoolPage.jsx` handles this by opening `ClassifyModal`, but any path that runs `_process()` with no such UI must handle it itself, or the check silently never appears.

**Rule:** treat a check as saved only when `saved_log_id` is set (on each per-division sub-run for a six-year split). Follow `_run_meeting_check_and_notify` / `_summarize_meeting_check`: tell the user the check awaits classification and link to `/school/{id}?tab=checks&resume_run={run_id}`, which reopens `ClassifyModal`. Files in `_zihuy_ctx` are gone by classification time (`_process()` deletes its temp dir) — `_restore_zihuy_paths` re-downloads them from `stored_file_paths`. Rows that merely list a planned response with nothing reported against it (no code, invoice, supplier or amount) never reach classification: `_without_placeholder_doch_rows` drops them, since no answer about them changes any number.

---

## Plan Presentation Rule (MANDATORY)

Whenever a plan is presented to the user (plan mode, `ExitPlanMode`, or any "here's what I'm going to do" summary), it must be written **entirely in Hebrew** — no English.

In addition, alongside the professional/technical explanation, include a **simplified version** of the plan written as if explaining it to a 5-year-old (שפה פשוטה כמו לילד בן 5) — short sentences, everyday words, no technical terms. Present both: the professional plan first, then a short "בפשטות:" section underneath.

---

## Local Dev Troubleshooting (Windows) — Orphaned `uvicorn --reload` Worker

**Symptom:** Backend code changes (new endpoints, edited logic) don't take effect in the browser even after the user closes and reopens the terminal running `uvicorn main:app --reload`. Requests to genuinely new routes return `404 Not Found` instead of hitting the route (e.g. instead of `403 Not authenticated`, which is what a real auth-protected route returns when hit without a token).

**Cause:** `uvicorn --reload` on Windows spawns a separate child worker process (via `multiprocessing`) that actually holds the listening socket and serves requests. Force-closing the parent/terminal (or `Stop-Process` on the parent PID) does **not** kill this child — it becomes orphaned, keeps the port bound, and keeps serving whatever code was loaded into its memory at the time it forked (i.e. stale code, from before the edit). A new `uvicorn` instance started afterward on the same port may appear to start successfully, but the old orphaned worker can still be the one actually answering requests. This can stack up silently across multiple restarts over days.

**How to detect it:** `Get-CimInstance Win32_Process -Filter "Name='python.exe'"` (PowerShell) and look for **more than one** python process, especially ones with `-c "from multiprocessing.spawn import spawn_main; spawn_main(parent_pid=...)"` in the command line whose `parent_pid` no longer corresponds to a running process.

**Fix:** Kill *all* `python.exe` processes related to the backend (both the reloader and any orphaned `--multiprocessing-fork` children), confirm the port is free (`Get-NetTCPConnection -LocalPort 8000 -State Listen`), then start a single fresh `uvicorn` instance. Verify with a direct `curl` to a known new route — a `403`/expected-auth response confirms the route is registered; a `404` means you're still hitting a stale process.

---

## Local Dev Troubleshooting — `vite.config.js` Proxy Changes Need a Full Restart

Adding a new entry to the `server.proxy` map in `frontend/vite.config.js` (e.g. a new backend router prefix) is **not hot-reloadable**. Vite's dev server proxy is configured once at server startup. If the frontend dev server (`npm run dev`) was already running when the entry was added, requests to that new prefix will silently fall through to the SPA's `index.html` (the React Router fallback) instead of reaching the backend — the browser gets HTML back where JSON was expected, which typically surfaces as a confusing frontend crash (e.g. `"X.map is not a function"`) rather than an obvious network error.

**Fix:** Stop and restart `npm run dev` (frontend only — the backend's `--reload` is unaffected) any time `vite.config.js` itself changes, then hard-refresh the browser.

---

## Manual Testing — Secretary/Finance File-Upload Request Email

Whenever the user wants to test the "request files from school before a Gefen/מחוז meeting" flow (the automated email sent to the secretary/finance contact asking them to upload files ahead of a meeting), use this exact workflow — do not re-derive it from scratch, and always remind the user of these steps when they ask to test this flow.

**Test school (fixed):** "לדוגמא" — `school_id = e044d506-0152-49f9-a737-e83c0d4e397c`

**Why this is safe:** `POST /schools/meetings/send-due-reminders` ([schools_router.py](backend/routers/schools_router.py)) is the cron-triggered endpoint (pg_cron every hour, sending Sun–Thu 08:00–16:00 Israel time) that emails every participant of every school's meeting due "tomorrow" (or Sat/Sun on a Thursday run), plus today's meetings ≥3 h ahead. With `school_id` it ignores the send window. It takes an optional `school_id` query param — **not used by the real cron trigger** — that, when set, limits it to only that school's due meetings. This makes it safe to run manually against real production data without emailing any other real school.

**Steps, every time:**
1. In the school card for "לדוגמא", delete any existing test meeting and create a new one (new meeting each time — this sidesteps the "already sent" per-meeting-and-date dedupe in the `meeting_reminders` table, so no DB cleanup step is needed):
   - `meeting_date` = tomorrow (or Sat/Sun if today is Thursday — the cron absorbs those on its Thursday run)
   - type = גפן or מחוז (NOT שוטף — the upload-request email only fires for these)
   - secretary or finance contact's email = the user's own test inbox
2. Make sure the local backend (`uvicorn`, port 8000) has picked up any recent code changes — watch for the orphaned `--reload` worker issue (separate section above).
3. Run this exact command in PowerShell (always against `localhost:8000`, never the live site — the live site hasn't necessarily deployed the `school_id` filter):
   ```powershell
   Invoke-WebRequest -Method POST `
     -Uri "http://localhost:8000/schools/meetings/send-due-reminders?school_id=e044d506-0152-49f9-a737-e83c0d4e397c" `
     -Headers @{ "X-Cron-Secret" = "<CRON_SECRET from .env>" }
   ```
4. Check the JSON response (`sent`/`failed`/`skipped_meetings`/`total_due` — `total_due` should be `1`) and the test inbox.

---

## External File Storage — Cloudflare R2 (large files served outside Supabase)

For large binary assets that shouldn't live in Supabase Storage or on Render's ephemeral disk (e.g. training videos), this project uses a private **Cloudflare R2** bucket (`gefenai-tutorial`), accessed server-side via the S3-compatible API (`boto3`), with short-lived **presigned URLs** handed to the authenticated frontend. See `backend/routers/training_videos_router.py` and the `training_videos` table for the reference implementation (nullable `org_id` column — `null` = visible to all orgs, otherwise scoped to one org, filtered server-side using the requesting user's `org_id`).

**R2 env vars:** `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME` (local `.env` + must also be set separately in Render's Environment tab for the backend service — they are **not** deployed via git).

**Lessons learned (apply these before spending time debugging what looks like a CORS/ORB issue):**

1. **Always `.strip()` env vars read for R2/external API config.** Pasting a value into Render's Environment UI can silently include a trailing newline. A malformed bucket name like `"gefenai-tutorial\n"` produces a broken request path, R2 returns an `application/xml` error body instead of the video, and the browser reports this as `net::ERR_BLOCKED_BY_ORB` — which looks exactly like a missing-CORS-header problem but isn't. `training_videos_router.py`'s `_env()` helper does this; follow the same pattern for any new external-storage env var. If ORB/CORS errors show up despite correct-looking config, inspect the actual **Request URL** in the Network tab first for stray `%0A`/whitespace before touching CORS settings.
2. **R2 buckets need an explicit CORS policy for browser access**, configured once via the Cloudflare dashboard (R2 → bucket → **Settings** → **CORS Policy**) — not settable via a bucket-scoped "Object Read & Write" API token (`PutBucketCors` requires Admin-level permissions, so a least-privilege token gets `AccessDenied`). Required whenever the frontend origin(s) change or a new bucket is created:
   ```json
   [
     {
       "AllowedOrigins": ["https://gefenai.co.il", "http://localhost:5173"],
       "AllowedMethods": ["GET", "HEAD"],
       "AllowedHeaders": ["*"],
       "ExposeHeaders": ["Content-Range", "Content-Length", "Accept-Ranges", "ETag"],
       "MaxAgeSeconds": 3600
     }
   ]
   ```
3. **Before uploading a new video, check its codec and remux if needed** — don't re-encode unless necessary:
   ```bash
   ffprobe -v error -show_entries stream=codec_type,codec_name -of default=noprint_wrappers=1 input.mkv
   # If video=h264 and audio=aac, a lossless, near-instant remux is enough:
   ffmpeg -y -i input.mkv -c copy -movflags +faststart output.mp4
   ```
   `-movflags +faststart` moves the `moov` atom to the front of the file so the browser can start playback/seeking without waiting on a request for the end of a multi-GB file — check with a quick MP4 box scan (`mdat` appearing before `moov` means it's missing) before assuming a file already has it.
4. **A cross-org access requirement (e.g. "only org X can see this video") belongs in the `training_videos.org_id` filter, server-side** — never rely on the presigned URL's obscurity alone for that. The presigned URL's short TTL (15 min) is about limiting link-sharing/caching exposure, not about enforcing who gets a URL in the first place.

---

## Cross-Org Security Test Suite (MANDATORY)

**Background:** a security audit found ~65 endpoints across the backend that checked a caller's *role* (owner/manager/advisor) but not that the specific resource (school_id, meeting_id, user_id, run_id, log_id, advisor_id, etc.) actually belongs to the caller's own `org_id` — letting a user from one org read/write another org's data via a known/guessed UUID. All known instances were fixed. An automated regression+IDOR suite now lives at `backend/tests/security/` (`conftest.py` + `test_idor_cross_org.py`), using FastAPI `TestClient` with a `get_current_user` dependency override (no real login/password needed) against two real orgs already in the live Supabase project. Run it with:
```
cd backend && python -m pytest tests/security/ -v
```
A passing run means, for every covered endpoint, both (a) a different org is rejected (403/404) and (b) the caller's own org still works (200) — catching both a missed access check AND an over-aggressive fix that broke legitimate access. This suite already caught 2 real vulnerabilities (`list_goals`, `list_meetings`) that an earlier manual-only fix pass missed — treat it as the authoritative check, not a formality.

**MANDATORY, without being asked:**
1. **Whenever you build or modify a backend endpoint that takes a `school_id`, `meeting_id`, `user_id`/`advisor_id`, `run_id`, or `log_id`** (or any other org-scoped resource identifier) as a path/query/body parameter: run `python -m pytest backend/tests/security/ -v` after the change, as part of that work — do not wait to be asked. If the new endpoint represents a new resource group not yet covered by the suite, add a pair of tests for it (cross-org-rejected + same-org-still-works) following the existing pattern in `test_idor_cross_org.py`, using the real org/resource ids already documented in `conftest.py`.
2. **Before every deployment (Pre-Deployment Flow below)**: check whether any pending change (per `dev-log.md`) touches such an endpoint. If yes, run the suite and report the pass/fail result to the user as part of the pre-deployment summary — do not proceed to ask for deployment approval without having run it first.
3. **Always report the result** (pass count, and the full detail of any failure) to the user in Hebrew — never silently run it and only mention it if something failed.
4. If a failure appears: treat a cross-org test that unexpectedly passes as a real, reportable vulnerability (not a flaky test) — fix the underlying endpoint, re-run, and only then proceed. Never weaken/delete a failing test to make the suite green.
5. This is app-level enforcement, not CI — it depends on this rule being followed each session. It does not replace the suite; it replaces relying on anyone's memory to run it.

As of the most recent full audit (2026-10-24), the suite covers 128 tests across all endpoint groups fixed in that audit plus later additions (`test_idor_cross_org.py` + `test_idor_cross_org_extended.py`). **Note:** list endpoints with NO resource-id parameter (e.g. `GET /schools/year-admin-data`) are also a leak vector — a query filtered only by year/status on a school-scoped table (no `org_id` column) returns every org's rows; scope them with `schools!inner(org_id)` + `.eq("schools.org_id", ...)`. Keep this number roughly current when adding more coverage.

### Recurring security cadence (MANDATORY — do not wait for the user to ask)

| Check | Frequency | What to do |
|---|---|---|
| Cross-org test suite (`pytest backend/tests/security/`) | Every relevant code change + before every deployment | Covered by the rules above — already automatic. |
| Dependency vulnerability scan (`pip-audit -r backend/requirements.txt`, `npm audit` in `frontend/`) | **At least once a month**, or whenever the user says anything like "תבדוק את מצב האבטחה" / "בדיקת אבטחה" / "סריקת אבטחה" | Run both, report any new findings in Hebrew, fix low-risk ones (patch-level bumps) directly; flag anything requiring a major-version bump or architecture change before touching it. |
| Full security posture review (OWASP-style, like the 2026-10-23/24 audit) | **Once a quarter**, OR before any significant new feature/integration, OR before onboarding a meaningful batch of new customer orgs | Re-run the full methodology: check for new missing org-ownership checks (grep for `school_id`/`meeting_id`/`user_id`/`run_id`/`log_id` path params without a `_require_*`/`_check_*` call), re-audit exceptional-condition handling (`.single()` usage, swallowed `HTTPException`), re-check security headers are still in place (backend `main.py` + the Render static site Headers page), and re-verify the Microsoft-tenant-conflict guard (`calendar_router.py`) is intact. |
| Ad-hoc check after anything suspicious | **Immediately**, same session, never deferred | If the user reports anything that smells like cross-org data leakage, duplicate/unexpected notifications, or unexplained access — treat it exactly like the 2026-10-24 Outlook-leak investigation: check the live DB data (read-only first), form a concrete theory, verify or rule it out before claiming anything, and report findings honestly including what couldn't be confirmed. |

**Do not rely on the user remembering to ask for any of the above on schedule.** If the project has a scheduled/cron reminder set up for this (see any `schedule`/cron entry referencing "בדיקת אבטחה" or "security check"), that is the primary trigger — treat a wake-up from it as an explicit instruction to run the monthly dependency scan (or the quarterly full review, if due) and report back, without needing further confirmation to start.

---

## Capacity & Quotas — "שימוש ומכסות" (MANDATORY)

The owner's biggest fear is a provider shutting the system down. Superadmin screen: ניהול מערכת → "שימוש ומכסות" (`/super-admin?tab=usage`, `PlatformUsagePanel.jsx`); backend `routers/platform_usage_router.py` (`/platform`).

**Current plans (update when they change):**
- **Supabase:** Pro, billing cycle on the 4th. **Spend Cap disabled on 2026-11-16.** With it enabled, exceeding any quota can make the project unresponsive or read-only. Never suggest re-enabling it. Quotas: egress 250GB, log ingestion 20GB, DB 8GB, storage 100GB. Compute: **Small (2GB RAM) since 2026-11-16 ~19:25** (was Nano, 428MB, memory commitment SEVERE); after the upgrade committed memory is ~55% of the SEVERE threshold. Net cost ≈ +$5/month after the $10 compute credit. PITR ($100/month) deliberately not enabled — the Pro daily backups (7 days) are the safety net.
- **Render:** Hobby workspace ($0) + API service on a **Standard** instance (2GB RAM, $25/month; invoices Aug–Oct 2026 = $25–25.60), Visa on file. 5GB bandwidth included, overage $0.15/GB, billed only, never suspends (Nov 2026 ≈ 25GB → ≈ $3).
- **Resend:** 50,000 emails/month, renews on the 12th.

**Automatic (no human):**
- pg_cron `platform-hourly-tick` → `POST /platform/hourly-tick`. At 07:00 Israel time, Sun–Thu, it runs the daily check: Resend usage and projection, Supabase DB/storage/connections, DB-server memory vs the SEVERE rule (0.9×RAM + 1GiB, from `/customer/v1/privileged/metrics`), and Render bandwidth/CPU/memory only where `RENDER_API_KEY` + `RENDER_SERVICE_IDS` are set. Requests/day appear only where `SUPABASE_PAT` exists. **Never put `SUPABASE_PAT` or `RENDER_API_KEY` on Render**: each controls the whole account (Render has no read-only keys). Both live only in the local `.env` (`RENDER_SERVICE_IDS=srv-d7l7rd9f9bms738e79b0,srv-d7mujufavr4c73fa32cg` = API + static site). In the weekly check, Claude reads requests/day and Render usage locally (`_render_section` / `GET /platform/usage` against the local backend). A Render bandwidth overage is billed only ($0.15/GB) and never suspends, so weekly is enough. The Render metrics API rejects `+00:00` timestamps (400) — use `_render_ts` (`Z` form); bandwidth points are in MB. The check is due from 07:00 until it succeeds, so a missed tick or a failed alert email is retried hourly.
- Each alert level is emailed once per cycle (`platform_settings.alert_state`): to geffen360@gmail.com via **Gmail** (never Resend, so it arrives even when Resend's quota is gone), plus a `platform_usage_alert` bell notification to superadmins.
- **DB-server memory creeps up between restarts (2026-12-23):** Committed_AS went 55% → 88% of SEVERE in 5 weeks after the Small upgrade, with flat load. A full "Restart project" (Supabase → Project Settings → General, evening only, 2–5 min down) resets it. Every hourly tick stores a sample in `platform_memory_samples` (service_role only, deny-all RLS, pruned after 400 days); `memory_trend` (pure) = today's change, daily rate since the last restart (a drop ≥10 points between samples = restart; measured from 6 h after it — right after a restart memory jumps ~10 points as services reconnect), days to SEVERE — shown on the screen and in the alert text. Alert levels 70/80/90/100 (lowered 2026-12-28: the checks read quiet hours, work-hour peaks run ~10 points higher) + `supabase-memory-projection` (SEVERE within 3 days, ≥3 days of history). An **evening check** at 18:00 Sun–Thu (until 21:00, `platform_settings.last_evening_check_at`) checks memory + connections only and shares `alert_state` with the morning check, so a problem leaves the evening to restart. Resolved memory/connection keys re-arm (`RECURRING_KEYS`).

### "אתחול שרת המסד" — restart procedure (MANDATORY order, decided 2026-12-28)
Triggered only by the user ("אתחול שרת המסד", "ניקוי הזיכרון של השרת", "תאתחל את השרת"). Never restart on your own initiative, not even after an alert. Always follow these steps in this order:
1. **Check (read-only):** `cd backend && python -I db_restart_check.py` (default window 30 min; `--minutes N`). It lists users with an open, visible tab (from `edge_logs`: the bell's `notifications` requests per `recipient_id` — a hidden tab asks nothing; ≥⅓ of the minutes = "עובד עכשיו", 4+ = "מסך פתוח בהמתנה", 1–3 = a lone request, usually a background job), users who saved changes (`school_activity` / `meeting_activity`), and checks running right now (`run_states`). Exit 0 = nobody. Also read the current memory % (`platform_usage_router._db_memory()` locally) so it can be compared afterwards. The user's own rows (their owner account, the "גפן AI" org — also written by local pytest runs) are named as such, not as customers.
2. **Report and ask:** tell the user in Hebrew who is active (name, org, "עובד עכשיו"/"בהמתנה"), whether a check is running, the memory %, and the time. Recommend waiting if a customer is working or a check is running, or if it's within ~5 minutes of a round hour (pg_cron jobs: 18:00 evening check + Outlook renewal, the hourly tick, the 5-minute jobs). Then ask **"האם להתקדם לאתחול?"** and wait for an explicit yes. A yes without step 1 doesn't count.
3. **If more than 10 minutes passed since step 1**, run it again and report before restarting.
4. **Restart:** `POST https://api.supabase.com/v1/projects/{ref}/restart` with `Authorization: Bearer {SUPABASE_PAT}` (local `.env` only). 2–5 minutes down; no data is lost (RAM only).
5. **Verify:** poll `GET /v1/projects/{ref}/health?services=db,rest` until healthy, then `GET https://gefen-kesafim-api.onrender.com/health`, then a simple DB query. Report to the user: how long it was down, memory before → after (right after a restart memory jumps ~10 points as services reconnect — expected), and that everything answers. If it isn't healthy within 10 minutes, say so at once and check the Supabase dashboard with the user.

**Every Resend send is counted:** `send_resend_email(..., org_id=..., kind=...)` writes `email_send_log` with Resend's own `x-resend-monthly-quota` header. **Any new Resend call site MUST pass `org_id` and `kind`**, or its emails are not attributed to an org. `tests/conftest.py` disables the log in tests (marker `real_record_send` to test it).

**Weekly manual check ("בדיקה שבועית") — egress + log-ingestion totals have no API (the per-source breakdown does, step 2a):**
- Reminders go to support@gefenai.co.il at 09:00, 12:00 and 15:00 on every work day from Sunday until the week's `platform_manual_checks` row is no longer `pending`.
- When the user sends Supabase Usage screenshots or writes "בדיקה שבועית", Claude:
  1. Reads egress, log ingestion and the billing-cycle dates, and reads Render (bandwidth, 7-day memory/CPU peak) locally via `_render_section`.
  2. Projects to the end of the cycle (linear, and also from the recent daily rate) and compares with earlier weeks (`platform_manual_checks`).
  2a. Measures what produces the logs, locally (read-only): for each of the previous week's 5 full Israel workdays (Sun–Thu, 00:00–24:00 = 22:00Z–22:00Z in winter, 21:00Z in summer) — total `edge_logs` requests and the count per `request.path`, via the Management API logs endpoint (`GET /v1/projects/{ref}/analytics/endpoints/logs`, `SUPABASE_PAT`; one `logs` table with a `source` column, `count()` not `count(*)`, explicit `limit`, max 24 h per call, ~8 s between calls or 429). Never a rolling "last 24 h" or a single day: a Sunday-morning window is mostly Saturday (~4x quieter), and workdays differ by ~30% among themselves. Judge each table by its ratio to an untouched one (`/rest/v1/notifications` while it is unchanged) and compare week over week; put the per-day totals in `values` (`edge_requests_by_day`) and name any table that grew. The baseline and the 2026-11-30 cache fixes being measured are in Claude's memory (`project_log_ingestion_reduction`).
  3. If a screenshot is missing or unclear, asks for exactly what is missing, one step at a time (supabase.com → Usage icon in the left menu → "Usage Summary").
  4. Records the result: `POST https://gefen-kesafim-api.onrender.com/platform/manual-check` with header `X-Cron-Secret: <CRON_SECRET from .env>` and body `{status: "ok"|"attention", week_start, values: {egress_gb, log_ingestion_gb, cycle_start, cycle_end, projected_*, render_bandwidth_gb, render_projected_overage_usd, render_memory_max_7d_mb}, verdict: "<Hebrew>"}`. Use `ok` **only** when every value is within quota through the end of the cycle; otherwise use `attention` and explain the issue to the user in simple Hebrew.
  5. Reports back to the user in Hebrew.
- **Before adding an org or a large import (e.g. thousands of schools), and once a month:** open the screen, do the weekly check, and read Render usage locally.

---

## Development Rules

1. **Always use plan mode** before implementing any new feature
2. All explanations to the user must be in **Hebrew**
3. Never hardcode API keys — always use `.env` / `.env.local`
4. **Do NOT touch** any file in `backend/logic/` (see Architecture Invariants §2)
5. After every change: append to `dev-log.md`
6. Run `npx vite build` after every frontend change to verify 0 errors
7. When adding a field to `schools`: run the DB migration via Management API (see above), update `SchoolIn` in `schools_router.py`, update frontend state in both `AdminPage.jsx` and `SchoolPage.jsx`
8. **See "Cross-Org Security Test Suite (MANDATORY)" above** — applies to any endpoint touching an org-scoped resource id
