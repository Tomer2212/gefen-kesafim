import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { advisorColumnNames } from "../constants/advisorPending";
import { createPortal } from "react-dom";
import { Link, useBlocker, useLocation, useNavigate } from "react-router-dom";
import axios from "axios";
import * as XLSX from "xlsx";
import { principalNames, gefenFilesResponsibleLines, meetingCoordinatorLines } from "../components/schoolContactLines";
import DirectorySymbolHint from "../components/DirectorySymbolHint";
import { Building2, Phone, Handshake, UsersRound } from "lucide-react";
import Sidebar from "../components/Sidebar";
import AddSchoolChooserModal from "../components/AddSchoolChooserModal";
import AddSchoolMethodChooser from "../components/AddSchoolMethodChooser";

// ── Shared visual language with SchoolPage.jsx's "פרטי בית הספר" tab ──
const SECTION_TITLE_CLS = "text-[23px] font-bold text-black flex items-center gap-2";
function sectionIcon(Icon, accentCls) {
  return (
    <span aria-hidden="true" className={`inline-flex items-center justify-center p-2 rounded-xl flex-shrink-0 ${accentCls}`}>
      <Icon className="w-4 h-4" strokeWidth={2} />
    </span>
  );
}
function sectionTitle(Icon, text, accentCls) {
  return <p className={SECTION_TITLE_CLS}>{text}{sectionIcon(Icon, accentCls)}</p>;
}
const SECTION_HEADER_CLS = "flex items-center justify-between pb-3 mb-4 border-b border-slate-200/60";
const TILE_CLS = "bg-slate-100/70 border border-slate-200/90 rounded-xl py-3.5 px-3 min-h-[76px]";
const TILE_LABEL_CLS = "text-[13px] font-medium text-gray-500 mb-1 block";
const OUTLINE_BTN_CLS = "border border-slate-300 hover:border-slate-400 text-slate-700 bg-white text-xs font-semibold px-3.5 py-2 rounded-lg transition-all";
import { MultiSelectChips } from "../components/MultiSelectChips";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { useDebouncedValue, useDebouncedCallback } from "../hooks/useDebouncedValue";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ImportMappingModal } from "../components/ImportMappingModal";
import { SchoolImportProblemsModal } from "../components/SchoolImportProblemsModal";
import { supabase } from "../lib/supabase";
import AdminCallsTab from "./AdminCallsTab";
import AdminCollectionTab from "./AdminCollectionTab";
import AdminPerformanceTab from "./AdminPerformanceTab";
import AdminIntegrationsTab from "./AdminIntegrationsTab";
import AdminMeetingsTab from "./AdminMeetingsTab";
import AdminConnectionsTab from "./AdminConnectionsTab";
import OrgSettingsTab from "./OrgSettingsTab";
import AdminAttendanceTab from "./AdminAttendanceTab";
import AgentChatWidget from "../components/AgentChatWidget";
import UserMeetingsConflictModal from "./UserMeetingsConflictModal";
import { SchoolNotesModal } from "../components/SchoolNotesModal";
import UserSchoolsConflictModal from "./UserSchoolsConflictModal";
import MeetingNavigationGuardModal from "../components/meetings/MeetingNavigationGuardModal";
import { AcademicYearSelector } from "../components/AcademicYearSelector";
import { DEFAULT_ACADEMIC_YEAR } from "../constants/academicYears";
import { DOMAIN_OPTIONS, DOMAIN_LEVEL_OPTIONS } from "../constants/domains";
import ColumnPickerButton, { loadColVisible } from "../components/tasks/ColumnPickerButton";
import ColumnFilterButton from "../components/tasks/ColumnFilterButton";
import { buildUserColumns, matchesUserColumnFilter, USERS_COL_LS_KEY, ALWAYS_VISIBLE_KEYS } from "../components/users/userColumns";
import { CONTROL_LETTER_STATUS_MAP, CONTROL_LETTER_STATUS_OPTIONS } from "../components/controlLetter/constants";
import { ColumnHeaderFilter, buildRowComparator, dateToNum, describeColumnFilter, passesAllColumnFilters } from "../components/table/columnFilters";
import { MEETING_SERVICE_TYPE_BREAKDOWN_COL_ORDER } from "../components/meetings/constants";
import { AdvisorSearch } from "../components/AdvisorSearch";
import HourMinuteInput from "../components/HourMinuteInput";
import { AccessSelector } from "../components/AccessSelector";
import AdminTasksTab from "./AdminTasksTab";
import { SLOT_LABELS, slotsForSchool } from "../components/meetings/meetingCoordinatorSlots";
import { GEFEN_FILES_SLOT_LABELS, gefenFilesSlotsForSchool, resolveGefenFilesResponsibleForSlot } from "../components/meetings/gefenFilesResponsibleSlots";
import { QuestionTooltip } from "../components/QuestionTooltip";
import { accountsDraftEqual, accountsDraftFromStage, accountsDraftFromView, accountsPayload, deriveStage, removedAccounts, schoolAccountsLabel, validateCoversList } from "../constants/gefenAccounts";
import { GefenAccountsEditor } from "../components/GefenAccountsEditor";
import { GefenAccountsRemovalModal } from "../components/GefenAccountsRemovalModal";
import { MINISTRY_STAGE_OPTIONS, MINISTRY_STAGE_OTHER, ministryStageLabel, matchMinistryStage, stageSuggestionForMinistryStage } from "../constants/ministryStages";
import { DISTRICT_OPTIONS } from "../constants/clientEntities";
import MeetingPlanModal from "../components/meetingPlan/MeetingPlanModal";
import GefenCurrentCoordinatorsPrompt, { shouldAskSeparateMeetings } from "../components/meetingPlan/GefenCurrentCoordinatorsPrompt";
import { DuplicateContactPhonesModal } from "../components/DuplicateContactPhonesModal";
import { duplicatePhonesToConfirm, duplicatePhonesKey } from "../components/contactPhoneDuplicates";
import { PLAN_TYPES, SEPARATE_KEY, normalizePlan, planSummary, planTypeSummary, planTypesForCard, spreadPlan } from "../constants/meetingPlan";
import DateField from "../components/DateField";
import SchoolRemovedModal from "../components/SchoolRemovedModal";
import SchoolProfileFieldTiles from "../components/SchoolProfileFieldTiles";
import { CLIENT_STATUS_OPTIONS, CONTACT_FIELD_COLUMNS, FINANCE_SOFTWARE_OPTIONS, FUNDING_METHOD_OPTIONS, SERVICE_TYPE_OPTIONS,
  accountsLabel, contactText, financeSoftwareDisplay, optionLabel } from "../components/admin/schoolFieldColumns";
import { FOUNDED_YEAR_ERROR, PROFILE_FIELD_KEYS, PROFILE_OTHER, PROFILE_SELECT_FIELDS, PROFILE_SELECT_KEYS, foundedYearForApi, isValidFoundedYear, matchProfileSelect, profileFieldLabel, profileOptions } from "../constants/schoolProfileFields";
import { GRADE_LEVEL_OPTIONS, GRADE_ORDER } from "../constants/gradeLevels";

// Tags school-data writes with the screen they came from, for the school card's "תיעוד פעולות"
// log (backend school_activity.py).
const surface = (name) => ({ headers: { "X-Client-Surface": name } });

// Plain-text-looking single-select dropdown (portal-based, like MultiSelectChips) used for the
// "תפקיד" column — looks like static text until clicked, opens a wide modern popover instead of
// the browser's native <select> list.
function RoleSelect({ value, options, onChange, disabled, title, ariaLabel }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState(null);
  const triggerRef = useRef(null);
  const dropdownRef = useRef(null);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 4, left: rect.left, width: rect.width * 1.3 });
  }, [open]);

  // Flip upward when a trigger near the bottom of the screen (e.g. the last rows of the
  // AdminPage users table) would otherwise render the dropdown partly below the viewport —
  // same fix as MultiSelectChips.jsx's "levels" dropdown.
  useLayoutEffect(() => {
    if (!open || !pos || !triggerRef.current || !dropdownRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const dropdownHeight = dropdownRef.current.getBoundingClientRect().height;
    const spaceBelow = window.innerHeight - rect.bottom - 4;
    const fitsAbove = rect.top - 4 - dropdownHeight >= 0;
    const desiredTop = dropdownHeight > spaceBelow && fitsAbove
      ? rect.top - 4 - dropdownHeight
      : rect.bottom + 4;
    if (Math.abs(desiredTop - pos.top) > 1) {
      setPos(p => ({ ...p, top: desiredTop }));
    }
  }, [open, pos]);

  useEffect(() => {
    if (!open) return;
    function handler(e) {
      if (triggerRef.current?.contains(e.target)) return;
      if (dropdownRef.current?.contains(e.target)) return;
      setOpen(false);
    }
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const handler = () => setOpen(false);
    window.addEventListener("scroll", handler, { capture: true, passive: true });
    return () => window.removeEventListener("scroll", handler, { capture: true });
  }, [open]);

  const current = options.find(o => o.value === value);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        title={title}
        aria-label={ariaLabel}
        onClick={() => setOpen(o => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={`text-sm text-slate-900 bg-transparent border-0 p-0 m-0 text-right ${disabled ? "opacity-40 cursor-not-allowed" : "cursor-pointer hover:text-blue-600"}`}
      >
        {current ? current.label : value}
      </button>
      {open && pos && createPortal(
        <div
          ref={dropdownRef}
          className="fixed z-[9999] border border-slate-200 rounded-2xl bg-white shadow-xl overflow-hidden"
          style={{ top: pos.top, left: pos.left, width: Math.max(pos.width, 150) }}
        >
          <div className="py-1.5" role="listbox">
            {options.map(o => (
              <button
                key={o.value}
                type="button"
                role="option"
                aria-selected={o.value === value}
                onClick={() => { onChange(o.value); setOpen(false); }}
                className={`w-full text-right px-4 py-2.5 text-sm flex items-center justify-between gap-2 transition-colors hover:bg-blue-50 ${o.value === value ? "text-blue-600 font-semibold bg-blue-50/60" : "text-slate-700"}`}
              >
                {o.label}
                {o.value === value && <span aria-hidden="true">✓</span>}
              </button>
            ))}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}

// Portal-based "..." row actions menu (like RoleSelect above) — rendered into <body> with
// `position: fixed` so it never gets silently clipped/covered by a sibling table row (plain
// `position: absolute` dropdowns nested in the table lose click hit-testing to later DOM
// siblings that also happen to be positioned elements — see MultiSelectChips.jsx for the same
// issue with a different symptom).
function UserActionsMenu({ open, onToggle, onClose, showResend, resending, resendResult, onResend, showMfaReset, resettingMfa, onResetMfa, onDelete, ariaLabel }) {
  const [pos, setPos] = useState(null);
  const triggerRef = useRef(null);
  const dropdownRef = useRef(null);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 4, left: rect.left });
  }, [open]);

  // Flip upward when a trigger near the bottom of the screen (e.g. the last rows of the
  // AdminPage users table) would otherwise render the menu partly below the viewport —
  // same fix as RoleSelect above and MultiSelectChips.jsx's "levels" dropdown.
  useLayoutEffect(() => {
    if (!open || !pos || !triggerRef.current || !dropdownRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const dropdownHeight = dropdownRef.current.getBoundingClientRect().height;
    const spaceBelow = window.innerHeight - rect.bottom - 4;
    const fitsAbove = rect.top - 4 - dropdownHeight >= 0;
    const desiredTop = dropdownHeight > spaceBelow && fitsAbove
      ? rect.top - 4 - dropdownHeight
      : rect.bottom + 4;
    if (Math.abs(desiredTop - pos.top) > 1) {
      setPos(p => ({ ...p, top: desiredTop }));
    }
  }, [open, pos]);

  useEffect(() => {
    if (!open) return;
    function handler(e) {
      if (triggerRef.current?.contains(e.target)) return;
      if (dropdownRef.current?.contains(e.target)) return;
      onClose();
    }
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    const handler = () => onClose();
    window.addEventListener("scroll", handler, { capture: true, passive: true });
    return () => window.removeEventListener("scroll", handler, { capture: true });
  }, [open, onClose]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={onToggle}
        aria-label={ariaLabel}
        aria-haspopup="menu"
        aria-expanded={open}
        className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-100 transition-colors"
      >
        <svg aria-hidden="true" className="w-4 h-4" fill="currentColor" viewBox="0 0 24 24">
          <circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/>
        </svg>
      </button>
      {open && pos && createPortal(
        <div
          ref={dropdownRef}
          role="menu"
          className="fixed z-[9999] bg-white rounded-xl shadow-lg border border-slate-100 py-1 min-w-[120px]"
          style={{ top: pos.top, left: pos.left }}
        >
          {showResend && (
            <>
              <button
                role="menuitem"
                type="button"
                onClick={onResend}
                disabled={resending}
                className="w-full text-right px-4 py-2 text-sm text-amber-600 hover:bg-amber-50 transition-colors disabled:opacity-40"
              >
                {resending ? "שולח..." : "שלח מחדש"}
              </button>
              {resendResult && (
                <p className={`px-4 pb-1 text-xs font-medium ${resendResult === "ok" ? "text-green-600" : "text-red-500"}`}>
                  {resendResult === "ok" ? "✓ נשלח" : "שגיאה"}
                </p>
              )}
              <div className="border-t border-slate-100 my-1" />
            </>
          )}
          {showMfaReset && (
            <>
              <button
                role="menuitem"
                type="button"
                onClick={onResetMfa}
                disabled={resettingMfa}
                className="w-full text-right px-4 py-2 text-sm text-amber-600 hover:bg-amber-50 transition-colors disabled:opacity-40"
              >
                {resettingMfa ? "מאפס..." : "אפס אימות דו-שלבי"}
              </button>
              <div className="border-t border-slate-100 my-1" />
            </>
          )}
          <button
            role="menuitem"
            type="button"
            onClick={onDelete}
            className="w-full text-right px-4 py-2 text-sm text-red-500 hover:bg-red-50 transition-colors"
          >
            מחק
          </button>
        </div>,
        document.body,
      )}
    </>
  );
}

// --- Admin schools table (ניהול → בתי ספר) ------------------------------------------------

// schools.stage, shown as "חשבונות במערכת גפן" — see SchoolPage.jsx's SCHOOL_STAGE_OPTIONS.
const ADMIN_SCHOOL_STAGE_LABEL = {
  yesodi:      "חשבון אחד – יסודי",
  beinayim:    'חשבון אחד – חט"ב',
  tikkon:      "חשבון אחד – עליונה",
  sheshshnati: 'שני חשבונות – חט"ב + עליונה',
  other:       "אחר",
};

// "Identity" columns mirror the equivalent columns on DashboardPage (same key/label), minus
// "advisor" (not relevant to the admin/financial view) — "שם מוסד" is always the frozen first
// column and isn't part of this movable list.
// Per-service-type "פגישות/שעות שבוצעו" columns (גפן / שוטף / גפן+שוטף / מחוז / ללא סוג) —
// mirror DashboardPage's MEETING_TYPE_BREAKDOWN_COLUMNS. Off by default here (unlike the rest
// of the admin columns, which default on) — see ADMIN_DEFAULT_COL_VISIBLE below.
const MEETING_TYPE_BREAKDOWN_COLUMNS = MEETING_SERVICE_TYPE_BREAKDOWN_COL_ORDER.flatMap(t => [
  { key: `meetings_completed_${t.key}`, label: `סה"כ פגישות ${t.label} שבוצעו`, breakdownType: t.key, breakdownMetric: "completed" },
  { key: `meetings_hours_${t.key}`,     label: `סה"כ שעות ${t.label} שבוצעו`,   breakdownType: t.key, breakdownMetric: "total_minutes" },
]);
const MEETING_TYPE_BREAKDOWN_COL_META = Object.fromEntries(
  MEETING_TYPE_BREAKDOWN_COLUMNS.map(c => [c.key, c])
);
const MEETING_TYPE_BREAKDOWN_KEYS = MEETING_TYPE_BREAKDOWN_COLUMNS.map(c => c.key);

// Column-picker groups, mirroring DashboardPage's "כללי" / "הקצאות" / "פגישות שבוצעו".
const ADMIN_IDENTITY_COLUMNS = [
  { key: "symbol",             label: "סמל מוסד" },
  { key: "city",                label: "עיר" },
  { key: "authority",           label: "בעלות" },
  { key: "ministry_stage",      label: "שלב חינוך" },
  { key: "stage",                label: "חשבונות במערכת גפן" },
  { key: "district",            label: "מחוז" },
  { key: "education_authority", label: "רשות חינוך" },
  { key: "sector",              label: "מגזר" },
  ...PROFILE_SELECT_FIELDS.map(f => ({ key: f.key, label: f.label })),
  { key: "founded_year",        label: "שנת ייסוד" },
  { key: "client_status",       label: "סטטוס לקוח" },
  { key: "finance_software",    label: "תוכנת כספים" },
  { key: "advisor_gefen",       label: "יועץ מלווה [גפן]" },
  { key: "advisor_current",     label: "יועץ מלווה [שוטף]" },
  { key: "advisor_district",    label: "יועץ מלווה [מחוז]" },
];
const ADMIN_ALLOCATION_COLUMNS = [
  { key: "meeting_allocation_gefen",   label: "הקצאת פגישות [גפן]" },
  { key: "meeting_allocation_current", label: "הקצאת פגישות [שוטף]" },
  { key: "meeting_allocation_district", label: "הקצאת פגישות [מחוז]" },
  { key: "meeting_duration_gefen",     label: "הקצאת זמן פגישה [גפן]" },
  { key: "meeting_duration_current",   label: "הקצאת זמן פגישה [שוטף]" },
  { key: "meeting_duration_district",  label: "הקצאת זמן פגישה [מחוז]" },
  { key: "meeting_plan",               label: "תוכנית עבודה" },
];
const ADMIN_MEETINGS_DONE_COLUMNS = [
  { key: "meetings_completed",  label: 'סה"כ פגישות שבוצעו' },
  { key: "meetings_hours",      label: 'סה"כ שעות שבוצעו' },
  ...MEETING_TYPE_BREAKDOWN_COLUMNS.map(c => ({ key: c.key, label: c.label })),
];

// The 3 per-service-type "יועץ מלווה [גפן/שוטף/מחוז]" lists (school_advisors_gefen/current/
// district) — same set used on SchoolPage's ליווי sub-sections.
const SERVICE_TYPE_TABS = [
  { key: "gefen", label: "גפן" },
  { key: "current", label: "שוטף" },
  { key: "district", label: "מחוז" },
];

const SECTOR_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "יהודי", label: "יהודי" },
  { value: "ערבי", label: "ערבי" },
  { value: "צ'רקסי", label: "צ'רקסי" },
  { value: "בדואי", label: "בדואי" },
  { value: "דרוזי", label: "דרוזי" },
];

// Which of the 3 typed advisor lists are mandatory, given the school's own "סוג שירות" value —
// gefen_current requires both גפן and שוטף advisors to be set. Mirrors SchoolPage.jsx/AddSchoolPage.jsx.
function activeServiceTypes(serviceType) {
  if (serviceType === "gefen") return ["gefen"];
  if (serviceType === "current") return ["current"];
  if (serviceType === "district") return ["district"];
  if (serviceType === "gefen_current") return ["gefen", "current"];
  if (serviceType === "takuma") return ["gefen"];
  return [];
}

// New admin/financial columns, per-school-year (stored in school_year_admin_data).
const ADMIN_DATA_COLUMNS = [
  { key: "service_type",          label: "סוג שירות" },
  { key: "order_method",          label: "אמצעי הזמנה" },
  { key: "order_amount_gefen",    label: 'מחיר כולל מע"מ' },
  { key: "hours_ordered",         label: "מספר שעות שהוזמנו" },
  { key: "rate",                  label: "תעריף" },
  { key: "payment_received",      label: "תשלום שהתקבל" },
  { key: "payment_requests_sent", label: "דרישות תשלום שנשלחו" },
  { key: "contract_sent",         label: "חוזה נשלח" },
  { key: "contract_received",     label: "חוזה התקבל" },
  { key: "contract_file",         label: "קובץ חוזה" },
  { key: "receipts_sent",         label: "אסמכתאות שנשלחו" },
  { key: "closure_parents_status",   label: "סגירת שנה-הורים" },
  { key: "closure_parents_notes",    label: "הערות סגירה-הורים" },
  { key: "closure_authority_status", label: "סגירת שנה-רשות" },
  { key: "closure_authority_notes",  label: "הערות סגירה-רשות" },
  { key: "quarterly_notes_1", label: "הערות רבעוניות - רבעון 1" },
  { key: "quarterly_notes_2", label: "הערות רבעוניות - רבעון 2" },
  { key: "quarterly_notes_3", label: "הערות רבעוניות - רבעון 3" },
  { key: "quarterly_notes_4", label: "הערות רבעוניות - רבעון 4" },
];

// "מכתב בקרה" columns — sourced from the selected year's control letters (one row per
// division, embedded as `control_letters` on that year's GET /schools/year-admin-data entry). A school may have 2 rows (שש-שנתי);
// this compact table shows a single picked value (see pickPrimaryControlLetter in
// DashboardPage.jsx) and is read-only here — editing happens per-division from the school's
// own "מכתב בקרה" tab, where each division has its own row.
const ADMIN_CONTROL_LETTER_COLUMNS = [
  { key: "control_letter_received_date",  label: "מכתב בקרה - תאריך קבלה" },
  { key: "control_letter_days_to_answer", label: "מכתב בקרה - ימים לתשובה" },
  { key: "control_letter_target_date",    label: "מכתב בקרה - תאריך יעד" },
  { key: "control_letter_status",         label: "מכתב בקרה - סטטוס" },
  { key: "control_letter_notes",          label: "מכתב בקרה - הערות" },
  { key: "control_letter_original_file",  label: "מכתב בקרה - מכתב מקורי" },
  { key: "control_letter_response_file",  label: "מכתב בקרה - מכתב תשובה" },
];

// "אנשי קשר" columns — same keys/labels as DashboardPage's CONTACT_COLUMNS, read-only here
// (contacts are edited in the school card). Read off the school row via schoolContactLines.
const ADMIN_CONTACT_COLUMNS = CONTACT_FIELD_COLUMNS;
const ADMIN_CONTACT_KEYS = ADMIN_CONTACT_COLUMNS.map(c => c.key);
const ADMIN_CONTACT_KEY_SET = new Set(ADMIN_CONTACT_KEYS);

// Columns added after users already had saved admin prefs — hidden by default, like the
// meeting breakdown columns (the back-fill effect also adds them hidden for saved prefs).
const ADMIN_HIDDEN_BY_DEFAULT_KEYS = ["education_authority", "sector", ...PROFILE_SELECT_KEYS, "founded_year", "client_status", "ministry_stage", "meeting_plan", ...ADMIN_CONTACT_KEYS];

function formatDDMMYY(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y.slice(2)}`;
}

function addDaysISO(iso, days) {
  if (!iso || days === null || days === undefined || days === "") return "";
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return "";
  d.setDate(d.getDate() + Number(days));
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${dd}`;
}

// Same picking rule as DashboardPage.jsx's pickPrimaryControlLetter — a school may have up
// to 2 control_letters rows (one per division); prefer an "open" one, else the most recent.
function pickPrimaryControlLetter(rows) {
  if (!rows || rows.length === 0) return null;
  const openStatuses = new Set(["in_progress", "problem", "further_fix"]);
  const open = rows.filter(r => openStatuses.has(r.status));
  const pool = open.length ? open : rows;
  return pool.reduce((latest, r) => {
    if (!latest) return r;
    if (!r.received_date) return latest;
    if (!latest.received_date) return r;
    return r.received_date > latest.received_date ? r : latest;
  }, null);
}

function controlLetterFieldValue(yad, field) {
  const primary = pickPrimaryControlLetter(yad?.control_letters);
  if (!primary) return null;
  if (field === "target_date") return addDaysISO(primary.received_date, primary.days_to_answer);
  return primary[field] ?? null;
}

const ADMIN_ALL_COLUMNS = [
  ...ADMIN_IDENTITY_COLUMNS, ...ADMIN_ALLOCATION_COLUMNS, ...ADMIN_MEETINGS_DONE_COLUMNS,
  ...ADMIN_DATA_COLUMNS, ...ADMIN_CONTROL_LETTER_COLUMNS, ...ADMIN_CONTACT_COLUMNS,
];

// Columns eligible for bulk-edit (ניהול → בתי ספר). Never symbol/name (not part of any set
// below — those two are display-only in this table to begin with) and never quarterly_notes_1-4
// (no single scalar value to replace — see dev-log). Two different semantics:
//  - "overwrite" fields: editing one selected cell replaces the value on all other selected
//    cells in that column (school_year_admin_data fields, or finance_software on `schools`).
//  - "advisor" fields: additive only — adding an advisor on one selected cell adds that same
//    advisor to the other selected cells' lists, without touching advisors already there.
const BULK_OVERWRITE_YEAR_ADMIN_FIELDS = new Set([
  "service_type", "client_status", "order_method", "order_method_other_text",
  "order_amount_gefen", "hours_ordered", "rate", "payment_received", "payment_requests_sent",
  "receipts_sent", "contract_sent", "contract_received",
  "closure_parents_status", "closure_authority_status",
  "meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district",
  "meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district",
  // Edited through MeetingPlanModal, not inline — see openMeetingPlan / applyMeetingPlanBulk.
  "meeting_plan",
]);
const BULK_OVERWRITE_SCHOOL_FIELDS = new Set(["finance_software", "finance_software_other_text", "education_authority", "sector", "ministry_stage", "ministry_stage_other_text", ...PROFILE_FIELD_KEYS]);
const BULK_ADVISOR_FIELDS = new Set(["advisor_gefen", "advisor_current", "advisor_district"]);

function bulkFieldKind(key) {
  if (BULK_ADVISOR_FIELDS.has(key)) return "advisor";
  if (BULK_OVERWRITE_YEAR_ADMIN_FIELDS.has(key) || BULK_OVERWRITE_SCHOOL_FIELDS.has(key)) return "overwrite";
  return null;
}

const ADVISOR_FIELD_TO_SERVICE_TYPE = { advisor_gefen: "gefen", advisor_current: "current", advisor_district: "district" };
const ADVISOR_FIELD_TO_LIST_FIELD = { advisor_gefen: "advisors_gefen", advisor_current: "advisors_current", advisor_district: "advisors_district" };
// Stable empty-object reference for schools with no year-admin row yet — keeps `SchoolRow`
// props referentially stable so React.memo can skip re-renders.
const EMPTY_OBJ = {};
// Hoisted sticky-cell styles (identical every row) so no fresh object is allocated per render.
const STICKY_HEADER_ROW_STYLE = { position: "sticky", top: 0, background: "rgba(241,245,249,0.97)", zIndex: 10, backdropFilter: "blur(8px)" };
const STICKY_HEADER_FIRST_CELL_STYLE = { position: "sticky", right: 0, zIndex: 11, background: "rgba(241,245,249,0.97)", minWidth: "14rem" };
const STICKY_ROW_FIRST_CELL_STYLE = { position: "sticky", right: 0, zIndex: 5, minWidth: "14rem" };
const ADMIN_DEFAULT_COL_ORDER = ADMIN_ALL_COLUMNS.map(c => c.key);
const ADMIN_DEFAULT_COL_VISIBLE = {
  ...Object.fromEntries(ADMIN_ALL_COLUMNS.map(c => [c.key, true])),
  // The per-service-type meeting breakdown columns are the one exception — hidden by default,
  // opt-in via "עמודות לתצוגה" (matches DashboardPage, where they're also off by default).
  ...Object.fromEntries(MEETING_TYPE_BREAKDOWN_KEYS.map(k => [k, false])),
  ...Object.fromEntries(ADMIN_HIDDEN_BY_DEFAULT_KEYS.map(k => [k, false])),
};
function isKnownAdminColumnKey(k) { return ADMIN_DEFAULT_COL_ORDER.includes(k); }

// Header sort/filter — the home screen's Excel-style ColumnHeaderFilter (components/table/
// columnFilters). Each row is {school, filterValues}; fmt decides how a column is filtered
// (text / textMulti = a value list + text conditions, int / money / hours / date = number
// conditions). Values are what the cell shows (labels, not raw codes), so the value list reads
// like the table.
const ADMIN_NAME_META = { key: "name", label: "שם מוסד", fmt: "text" };
const ADMIN_COLUMN_FMT = {
  meeting_allocation_gefen: "int", meeting_allocation_current: "int", meeting_allocation_district: "int",
  meeting_duration_gefen: "hours", meeting_duration_current: "hours", meeting_duration_district: "hours",
  meetings_completed: "int", meetings_hours: "hours",
  ...Object.fromEntries(MEETING_TYPE_BREAKDOWN_COLUMNS.map(c => [c.key, c.breakdownMetric === "total_minutes" ? "hours" : "int"])),
  order_method: "textMulti", advisor_gefen: "textMulti", advisor_current: "textMulti", advisor_district: "textMulti",
  order_amount_gefen: "money", rate: "money", payment_received: "money",
  payment_requests_sent: "money", receipts_sent: "money", hours_ordered: "int",
  control_letter_received_date: "date", control_letter_target_date: "date", control_letter_days_to_answer: "int",
  founded_year: "int",
};
const ADMIN_FILTER_META = [
  ADMIN_NAME_META,
  ...ADMIN_ALL_COLUMNS.map(c => ({ key: c.key, label: c.label, fmt: ADMIN_COLUMN_FMT[c.key] || "text" })),
];
const ADMIN_FILTER_META_BY_KEY = Object.fromEntries(ADMIN_FILTER_META.map(m => [m.key, m]));

function yesNo(v, yes, no) { return v === true ? yes : v === false ? no : null; }

// filterValues of one school — also what sorting compares. null = empty cell.
function adminFilterValues(school, yad, quarterly) {
  const out = {
    name: school.name || null,
    symbol: school.symbol || null,
    city: school.city || null,
    authority: school.authority || null,
    ministry_stage: ministryStageLabel(school) || null,
    stage: accountsLabel(school, yad) || null,
    district: school.district || null,
    education_authority: school.education_authority || null,
    sector: school.sector || null,
    ...Object.fromEntries(PROFILE_SELECT_KEYS.map(k => [k, profileFieldLabel(school, k) || null])),
    founded_year: school.founded_year ?? null,
    client_status: optionLabel(CLIENT_STATUS_OPTIONS, yad.client_status),
    finance_software: financeSoftwareDisplay(school) || null,
    advisor_gefen: advisorColumnNames(school, "gefen"),
    advisor_current: advisorColumnNames(school, "current"),
    advisor_district: advisorColumnNames(school, "district"),
    meeting_plan: planSummary(yad.meeting_plan) || null,
    meetings_completed: school.meetings_stats?.completed ?? null,
    meetings_hours: school.meetings_stats?.total_minutes ?? null,
    service_type: optionLabel(SERVICE_TYPE_OPTIONS, yad.service_type),
    order_method: (yad.order_method || []).map(v => optionLabel(FUNDING_METHOD_OPTIONS, v)),
    contract_sent: yesNo(yad.contract_sent, "כן", "לא"),
    contract_received: yesNo(yad.contract_received, "כן", "לא"),
    contract_file: yad.contract_file_name || null,
    closure_parents_status: yesNo(yad.closure_parents_status, "סגור", "לא סגור"),
    closure_authority_status: yesNo(yad.closure_authority_status, "סגור", "לא סגור"),
    control_letter_received_date: dateToNum(controlLetterFieldValue(yad, "received_date")),
    control_letter_target_date: dateToNum(controlLetterFieldValue(yad, "target_date")),
    control_letter_days_to_answer: controlLetterFieldValue(yad, "days_to_answer"),
    control_letter_status: optionLabel(CONTROL_LETTER_STATUS_OPTIONS, controlLetterFieldValue(yad, "status")),
    control_letter_notes: controlLetterFieldValue(yad, "notes") || null,
    control_letter_original_file: controlLetterFieldValue(yad, "original_letter_file_name") || null,
    control_letter_response_file: controlLetterFieldValue(yad, "response_letter_file_name") || null,
  };
  for (const c of MEETING_TYPE_BREAKDOWN_COLUMNS) {
    out[c.key] = school.meetings_stats?.by_type?.[c.breakdownType]?.[c.breakdownMetric] ?? null;
  }
  for (const k of ADMIN_CONTACT_KEYS) out[k] = contactText(school, k) || null;
  for (const q of ["1", "2", "3", "4"]) {
    const summary = quarterly?.[q];
    out[`quarterly_notes_${q}`] = summary?.count ? (summary.latest_segment?.content || `(${summary.count} הערות)`) : null;
  }
  // Plain year-admin numbers (allocations, durations, amounts).
  for (const c of ADMIN_FILTER_META) {
    if (out[c.key] === undefined) {
      const v = yad[c.key];
      out[c.key] = v === undefined || v === "" ? null : v;
    }
  }
  return out;
}

// Saved filters (localStorage) from before the header filter changed had another shape —
// keep only specs ColumnHeaderFilter understands, on known columns.
function validAdminFilters(saved) {
  if (!saved || typeof saved !== "object") return {};
  return Object.fromEntries(Object.entries(saved).filter(([k, spec]) =>
    ADMIN_FILTER_META_BY_KEY[k] && spec && (
      (spec.mode === "values" && Array.isArray(spec.selected)) ||
      (spec.mode === "custom" && spec.cond1 && spec.cond2)
    )));
}

// "סוכן ניהול" (agent_router.filter_schools_table) still sends {op, value} / {op: "in", values:
// raw codes}; translate to ColumnHeaderFilter specs over the labels filterValues hold.
const AGENT_SELECT_LABELS = {
  service_type: SERVICE_TYPE_OPTIONS,
  client_status: CLIENT_STATUS_OPTIONS,
  order_method: FUNDING_METHOD_OPTIONS,
  contract_sent: [{ value: "yes", label: "כן" }, { value: "no", label: "לא" }],
  contract_received: [{ value: "yes", label: "כן" }, { value: "no", label: "לא" }],
  control_letter_status: [...CONTROL_LETTER_STATUS_OPTIONS.filter(o => o.value), { value: "__none__", label: "__BLANK__" }],
};
function adminFiltersFromAgent(filters) {
  const out = {};
  for (const [key, f] of Object.entries(filters || {})) {
    if (!ADMIN_FILTER_META_BY_KEY[key] || !f) continue;
    if (f.op === "in") {
      // ministry_stage / sector values are their Hebrew labels already.
      const options = AGENT_SELECT_LABELS[key];
      const selected = (f.values || []).map(v => (options ? optionLabel(options, v) : v)).filter(Boolean);
      if (selected.length) out[key] = { mode: "values", selected };
    } else if (f.value !== "" && f.value !== null && f.value !== undefined) {
      // "hours" columns take the value in hours, as their label says ('סה"כ שעות שבוצעו').
      const op = f.op === "equals" ? "eq" : f.op;
      out[key] = { mode: "custom", cond1: { op, value: String(f.value) }, joiner: "AND", cond2: { op: "eq", value: "" } };
    }
  }
  return out;
}

function formatAdminMeetingHours(totalMinutes) {
  if (!totalMinutes) return "—";
  const h = Math.floor(totalMinutes / 60);
  const m = totalMinutes % 60;
  if (h === 0) return `${m} דק'`;
  if (m === 0) return `${h} שעות`;
  return `${h}:${String(m).padStart(2, "0")} שעות`;
}

function formatUpdatedAt(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleDateString("he-IL");
  } catch {
    return "";
  }
}

// Thousands-separated (no decimal) display for amount fields like "מחיר כולל מע"מ" — "" for empty.
function formatAmount(v) {
  return v === null || v === undefined || v === "" ? "" : Math.round(Number(v)).toLocaleString("he-IL");
}

// Strips thousands separators back to a plain number (or null if empty) for saving.
function parseAmount(raw) {
  const stripped = String(raw).replace(/,/g, "").trim();
  return stripped === "" ? null : Number(stripped);
}

// Plain/flat field style for the admin table's editable cells (service_type, order_amount_gefen,
// numeric fields, contract_sent/contract_received) — mirrors SchoolPage's editFieldCls (the thin
// border-slate-300 look used in "פרטי מוסד"), instead of the heavier rounded/bordered .input-field
// box, so these columns read like decisive plain values rather than boxy form fields.
const ADMIN_FIELD_CLS = "text-sm text-slate-700 border rounded-md px-2 py-0.5 bg-transparent border-slate-300 focus:outline-none focus:ring-1 focus:border-blue-400 focus:ring-blue-100";
// Typed-in cells (numbers / free text): no box until clicked — the table reads as plain values,
// and only the field being edited shows its frame. A light hover background hints it's editable.
// Selects keep ADMIN_FIELD_CLS so a dropdown still looks choosable.
const ADMIN_INPUT_CLS = "text-sm text-slate-700 border rounded-md px-2 py-0.5 bg-transparent border-transparent placeholder:text-slate-400 hover:bg-slate-100 focus:bg-white focus:placeholder:text-transparent focus:outline-none focus:ring-1 focus:border-blue-400 focus:ring-blue-100";

const SCHOOL_STAGE_OPTIONS = [
  { value: "",            label: "בחר חשבונות במערכת גפן",                 divisionType: null },
  { value: "yesodi",      label: ADMIN_SCHOOL_STAGE_LABEL.yesodi,      divisionType: "yesodi" },
  { value: "beinayim",    label: ADMIN_SCHOOL_STAGE_LABEL.beinayim,    divisionType: "beinayim" },
  { value: "tikkon",      label: ADMIN_SCHOOL_STAGE_LABEL.tikkon,      divisionType: "tikkon" },
  { value: "sheshshnati", label: ADMIN_SCHOOL_STAGE_LABEL.sheshshnati, divisionType: null },
  { value: "other",       label: ADMIN_SCHOOL_STAGE_LABEL.other,       divisionType: null },
];

function validateSecretaryPhone(phone) {
  if (!phone) return "";
  if (phone.length !== 10 || !phone.startsWith("05")) return "10 ספרות, חייב להתחיל ב-05";
  return "";
}

function validateSchoolPhone(phone) {
  if (!phone) return "";
  if (!/^\d{9,10}$/.test(phone)) return "9 או 10 ספרות בלבד";
  return "";
}

// Normalize a digits-only phone value coming from the schools Excel import so it always
// carries a leading Israeli 0. Excel files often store the number without the leading 0
// (e.g. "544201796", "25334461") or with an international country code (e.g. "+972-54-...",
// "00972...", "972..."). Applied ONLY on the import path — manual entry has its own validation.
//   00972XXXXXXXXX / 972XXXXXXXXX  -> 0XXXXXXXXX   (country code -> leading 0)
//   5XXXXXXXX / 2XXXXXXX ...       -> 05XXXXXXXX / 02XXXXXXX  (missing leading 0 -> add it)
//   0XXXXXXXXX                     -> unchanged (already valid)
function normalizeImportedPhone(digits) {
  let s = String(digits || "").replace(/\D/g, "");
  if (!s) return "";
  if (s.startsWith("00972")) return "0" + s.slice(5);
  if (s.startsWith("972")) return "0" + s.slice(3);
  if (!s.startsWith("0")) return "0" + s;
  return s;
}

const PRINCIPAL_TICHON_ROW  = { label: "מנהל/ת חט\"ע", nameField: "principal_name",         phoneField: "principal_phone",         emailField: "principal_email",         dayOffField: "principal_day_off",         coordValue: "principal", slotRoleKey: "principal" };
const PRINCIPAL_SINGLE_ROW  = { label: "מנהל/ת",       nameField: "principal_name",         phoneField: "principal_phone",         emailField: "principal_email",         dayOffField: "principal_day_off",         coordValue: "principal", slotRoleKey: "principal" };
const PRINCIPAL_CHATIVA_ROW = { label: "מנהל/ת חט\"ב", nameField: "principal_chativa_name", phoneField: "principal_chativa_phone", emailField: "principal_chativa_email", dayOffField: "principal_chativa_day_off", coordValue: "principal_chativa", slotRoleKey: "principal_chativa" };

const SECRETARY_ROW          = { label: "מנהלנ/ית",       nameField: "secretary_name",       phoneField: "secretary_phone",       emailField: "secretary_email",       dayOffField: "secretary_day_off",       coordValue: "secretary", slotRoleKey: "secretary" };
const SECRETARY_CHATIVA_ROW  = { label: "מנהלנ/ית חט\"ב", nameField: "secretary_chativa_name", phoneField: "secretary_chativa_phone", emailField: "secretary_chativa_email", dayOffField: "secretary_chativa_day_off", coordValue: "secretary_chativa", slotRoleKey: "secretary_chativa" };
const FINANCE_ROW            = { label: "אחראי/ת כספים",       nameField: "finance_contact_name",       phoneField: "finance_contact_phone",       emailField: "finance_contact_email",       dayOffField: "finance_contact_day_off",       coordValue: "finance_contact", slotRoleKey: "finance_contact" };
const FINANCE_CHATIVA_ROW    = { label: "אחראי/ת כספים חט\"ב", nameField: "finance_contact_chativa_name", phoneField: "finance_contact_chativa_phone", emailField: "finance_contact_chativa_email", dayOffField: "finance_contact_chativa_day_off", coordValue: "finance_contact_chativa", slotRoleKey: "finance_contact_chativa" };

const CONTACT_ROWS = [SECRETARY_ROW, FINANCE_ROW];

const WEEKDAY_OPTIONS = [
  { value: "sun", label: "א" },
  { value: "mon", label: "ב" },
  { value: "tue", label: "ג" },
  { value: "wed", label: "ד" },
  { value: "thu", label: "ה" },
  { value: "fri", label: "ו" },
];

const STUDY_DAY_OPTIONS = [
  ...WEEKDAY_OPTIONS,
  { value: "sat", label: "ש" },
];

const SUPERVISION_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "ממלכתי", label: "ממלכתי" },
  { value: "ממלכתי דתי", label: "ממלכתי דתי" },
  { value: "חרדי", label: "חרדי" },
];


const ROLE_SORT_ORDER = { owner: 0, manager: 1, advisor: 2 };
function sortByRole(arr) { return [...arr].sort((a, b) => (ROLE_SORT_ORDER[a.role] ?? 3) - (ROLE_SORT_ORDER[b.role] ?? 3)); }


const HEBREW_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"];

function DeleteConfirmModal({ title, subtitle, message, error, onConfirm, onCancel, confirming }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="delete-modal-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-sm flex flex-col gap-4"
      >
        <div>
          <h2 id="delete-modal-title" className="font-bold text-slate-900 text-lg">{title}</h2>
          {subtitle && <p className="text-sm text-slate-500 mt-0.5">{subtitle}</p>}
        </div>
        <p className="text-sm text-slate-600 leading-relaxed">{message}</p>
        {error && <p role="alert" className="text-sm text-red-600 font-medium">{error}</p>}
        <div className="flex gap-3">
          <button
            onClick={onConfirm}
            disabled={confirming}
            className="text-sm px-5 py-2 rounded-xl font-semibold text-white transition-colors disabled:opacity-60"
            style={{ background: "#dc2626" }}
          >
            {confirming ? "מוחק..." : "מחק בכל זאת"}
          </button>
          <button onClick={onCancel} disabled={confirming} className="btn-ghost text-sm px-5 py-2">
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

function RoleChangeConfirmModal({ userName, oldRole, newRole, onConfirm, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const labels = { owner: "בעלים", manager: "מנהל", advisor: "יועץ" };
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="role-confirm-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-sm flex flex-col gap-5"
      >
        <h2 id="role-confirm-title" className="font-bold text-slate-900 text-lg">שינוי תפקיד</h2>
        <p className="text-sm text-slate-600 leading-relaxed">
          האם אתה בטוח שאתה רוצה לשנות את התפקיד של{" "}
          <span className="font-semibold text-slate-800">{userName}</span>{" "}
          מ<span className="font-semibold text-slate-800">'{labels[oldRole] || oldRole}'</span>{" "}
          ל<span className="font-semibold text-slate-800">'{labels[newRole] || newRole}'</span>?
        </p>
        <div className="flex gap-3">
          <button onClick={onConfirm} className="btn-blue text-sm px-6 py-2">כן</button>
          <button onClick={onCancel} className="btn-ghost text-sm px-6 py-2">לא</button>
        </div>
      </div>
    </div>
  );
}

function validateSymbol(val) {
  if (!val) return "סמל מוסד הוא שדה חובה";
  if (val.length < 5 || val.length > 6) return "נדרש 5 או 6 ספרות";
  return "";
}

const EMPTY_FORM = { name: "", symbol: "", city: "", authority: "", stage: "", ministry_stage: "", ministry_stage_other_text: "", finance_software: "", finance_software_other_text: "", principal_name: "", principal_phone: "", principal_email: "", secretary_name: "", secretary_phone: "", secretary_email: "", finance_contact_name: "", finance_contact_phone: "", finance_contact_email: "", school_phone: "", address: "", district: "", restrict_access_to: null, extra_contacts: [], principal_day_off: [], secretary_day_off: [], finance_contact_day_off: [], meeting_coordinator: null, meeting_coordinators: {}, gefen_files_responsible: {}, principal_chativa_name: "", principal_chativa_phone: "", principal_chativa_email: "", principal_chativa_day_off: [], principal_same_person: true, secretary_chativa_name: "", secretary_chativa_phone: "", secretary_chativa_email: "", secretary_chativa_day_off: [], secretary_same_person: true, finance_contact_chativa_name: "", finance_contact_chativa_phone: "", finance_contact_chativa_email: "", finance_contact_chativa_day_off: [], finance_same_person: true, education_authority: "", sector: "", supervision: "", grade_levels: [], study_days: [], student_count: "", advisor_pending_types: [], ...Object.fromEntries(PROFILE_FIELD_KEYS.map(k => [k, ""])) };

const IMPORT_FIELDS_BASE = [
  { key: "name",                  label: "שם בית ספר",          required: true, requiredUnlessFill: true },
  { key: "symbol",                label: "סמל מוסד",             required: true },
  { key: "city",                  label: "עיר",                  required: false },
  { key: "authority",             label: "בעלות",                required: false },
  { key: "ministry_stage",        label: "שלב חינוך",            required: false, hint: 'כפי שמוגדר במשרד החינוך — יסודי בלבד / חט"ב בלבד / עליונה בלבד / יסודי וחט"ב / חט"ב + עליונה / יסודי ועליונה / יסודי חט"ב ועליונה. ערך אחר יישמר כ"אחר" עם הטקסט המקורי' },
  { key: "stage",                 label: "חשבונות במערכת גפן",     required: false, hint: 'חשבון אחד יסודי / חשבון אחד חט"ב / חשבון אחד עליונה / שש שנתי (שני חשבונות חט"ב + עליונה) / אחר. אם העמודה ריקה ושלב החינוך הוא "יסודי בלבד" / "חט"ב בלבד" / "עליונה בלבד" — יושלם אוטומטית' },
  { key: "finance_software",      label: "תוכנת כספים",          required: false, hint: "כספים 2000 / פייסקול / סקולקאש / אחר" },
  { key: "address",               label: "כתובת",                required: false },
  { key: "district",              label: "מחוז",                 required: false, hint: "צפון / דרום / מרכז / ירושלים / תל-אביב / חיפה / חינוך התיישבותי / חרדי" },
  { key: "school_phone",          label: "טלפון בית הספר",       required: false },
  { key: "principal_name",        label: "שם מנהל/ת",            required: false },
  { key: "principal_phone",       label: "טלפון מנהל/ת",         required: false },
  { key: "principal_email",       label: "מייל מנהל/ת",           required: false },
  { key: "secretary_name",        label: "שם מנהלנ/ית",          required: false },
  { key: "secretary_phone",       label: "טלפון מנהלנ/ית",       required: false },
  { key: "secretary_email",       label: "מייל מנהלנ/ית",         required: false },
  { key: "finance_contact_name",  label: "שם אחראי/ת כספים",     required: false },
  { key: "finance_contact_phone", label: "טלפון אחראי/ת כספים",  required: false },
  { key: "finance_contact_email", label: "מייל אחראי/ת כספים",    required: false },
  { key: "principal_chativa_name",  label: 'שם מנהל/ת חט"ב',        required: false, hint: 'רלוונטי רק לבית ספר שש-שנתי עם מנהל/ת נפרד/ת לחט"ב' },
  { key: "principal_chativa_phone", label: 'טלפון מנהל/ת חט"ב',     required: false },
  { key: "principal_chativa_email", label: 'מייל מנהל/ת חט"ב',      required: false },
  { key: "secretary_chativa_name",  label: 'שם מנהלנ/ית חט"ב',      required: false, hint: 'רלוונטי רק לבית ספר שש-שנתי עם מנהלנ/ית נפרד/ת לחט"ב' },
  { key: "secretary_chativa_phone", label: 'טלפון מנהלנ/ית חט"ב',   required: false },
  { key: "secretary_chativa_email", label: 'מייל מנהלנ/ית חט"ב',    required: false },
  { key: "finance_contact_chativa_name",  label: 'שם אחראי/ת כספים חט"ב',   required: false, hint: 'רלוונטי רק לבית ספר שש-שנתי עם אחראי/ת כספים נפרד/ת לחט"ב' },
  { key: "finance_contact_chativa_phone", label: 'טלפון אחראי/ת כספים חט"ב', required: false },
  { key: "finance_contact_chativa_email", label: 'מייל אחראי/ת כספים חט"ב',  required: false },
  { key: "coordinator_gefen",            label: "מתאם פגישות — גפן",                required: false, ranked: 3, hint: 'מנהל/ת / מנהלנ/ית / אחראי/ת כספים — או שם/מייל/טלפון של איש קשר. עד 3 עמודות לפי סדר עדיפות. רלוונטי רק לבית ספר שאינו שש-שנתי עם סוג שירות הכולל גפן/תקומה' },
  { key: "coordinator_gefen_tichon",     label: 'מתאם פגישות — גפן תיכון',          required: false, ranked: 3, hint: "כנ\"ל — בית ספר שש-שנתי, חטיבת תיכון" },
  { key: "coordinator_gefen_beinayim",   label: 'מתאם פגישות — גפן חט"ב',           required: false, ranked: 3, hint: "כנ\"ל — בית ספר שש-שנתי, חטיבת ביניים" },
  { key: "coordinator_current",          label: "מתאם פגישות — שוטף",               required: false, ranked: 3, hint: "כנ\"ל — בית ספר שאינו שש-שנתי, סוג שירות הכולל שוטף" },
  { key: "coordinator_current_tichon",   label: 'מתאם פגישות — שוטף תיכון',         required: false, ranked: 3, hint: "כנ\"ל — בית ספר שש-שנתי, חטיבת תיכון" },
  { key: "coordinator_current_beinayim", label: 'מתאם פגישות — שוטף חט"ב',          required: false, ranked: 3, hint: "כנ\"ל — בית ספר שש-שנתי, חטיבת ביניים" },
  { key: "coordinator_district",         label: "מתאם פגישות — מחוז",               required: false, ranked: 3, hint: "כנ\"ל — סוג שירות מחוז (אף פעם לא מתפצל לפי חטיבה)" },
  { key: "service_type",          label: "סוג שירות",             required: true, hint: "גפן / שוטף / גפן+שוטף / מחוז / תקומה" },
  { key: "client_status",         label: "סטטוס לקוח",            required: true, hint: "פעיל / לא פעיל / בתהליך / לקוח עבר" },
  { key: "advisor_gefen",         label: "יועץ מלווה — גפן",      required: false, requiredOneOf: "advisors", requiredOneOfLabel: "יועץ מלווה", hint: "שם מלא / אימייל / טלפון — אחד או כמה, מופרדים בפסיק (ניתן להשאיר תא ריק בשורה שלא נדרש לה)" },
  { key: "advisor_current",       label: "יועץ מלווה — שוטף",     required: false, requiredOneOf: "advisors", requiredOneOfLabel: "יועץ מלווה", hint: "שם מלא / אימייל / טלפון — אחד או כמה, מופרדים בפסיק (ניתן להשאיר תא ריק בשורה שלא נדרש לה)" },
  { key: "advisor_district",      label: "יועץ מלווה — מחוז",     required: false, requiredOneOf: "advisors", requiredOneOfLabel: "יועץ מלווה", hint: "שם מלא / אימייל / טלפון — אחד או כמה, מופרדים בפסיק (ניתן להשאיר תא ריק בשורה שלא נדרש לה)" },
  { key: "education_authority",    label: "רשות חינוך",           required: false },
  { key: "sector",                label: "מגזר",                 required: false, hint: "יהודי / ערבי / צ'רקסי / בדואי / דרוזי" },
  { key: "supervision",           label: "פיקוח",                required: false, hint: "ממלכתי / ממלכתי דתי / חרדי" },
  { key: "grade_levels",          label: "שכבות לימוד",          required: false, hint: "טווח (גן-ו, ט-יד) או רשימה מופרדת בפסיקים מתוך גן,א,ב,...,יב,יג,יד" },
  { key: "study_days",            label: "ימי לימוד",            required: false, hint: "רשימה מופרדת בפסיקים מתוך א,ב,ג,ד,ה,ו,ש" },
  { key: "student_count",         label: "מס' תלמידים",          required: false, hint: "מספר בלבד" },
  { key: "education_type",        label: "סוג חינוך",            required: false, hint: "רגיל / מיוחד (כל ערך אחר יישמר כ\"אחר\" עם הטקסט)" },
  { key: "legal_status",          label: "מעמד משפטי",           required: false, hint: "רשמי / פטור / מוכר שאינו רשמי / תרבותי-ייחודי (כל ערך אחר יישמר כ\"אחר\" עם הטקסט)" },
  { key: "teaching_language",     label: "שפת לימודים",          required: false, hint: "עברית / ערבית / אנגלית / יידיש (כל ערך אחר יישמר כ\"אחר\" עם הטקסט)" },
  { key: "founded_year",          label: "שנת ייסוד",            required: false, hint: "4 ספרות, למשל 1985" },
  { key: "meeting_allocation_gefen",    label: "הקצאת פגישות [גפן]",    required: false, hint: "מספר" },
  { key: "meeting_allocation_current",  label: "הקצאת פגישות [שוטף]",   required: false, hint: "מספר" },
  { key: "meeting_allocation_district", label: "הקצאת פגישות [מחוז]",   required: false, hint: "מספר" },
  { key: "meeting_duration_gefen",      label: "זמן לפגישה [גפן]",      required: false, hint: 'שעות:דקות ("1:30"), דקות ("90") או "שעה וחצי"' },
  { key: "meeting_duration_current",    label: "זמן לפגישה [שוטף]",     required: false, hint: 'שעות:דקות ("1:30"), דקות ("90") או "שעה וחצי"' },
  { key: "meeting_duration_district",   label: "זמן לפגישה [מחוז]",     required: false, hint: 'שעות:דקות ("1:30"), דקות ("90") או "שעה וחצי"' },
  { key: "general_notes",         label: "הערות כלליות",         required: false, hint: "טקסט חופשי — יתווסף לאזור ההערות בכרטיס בית הספר בשם \"מיובא מאקסל\"" },
];

// The wide mapping window ("מיפוי עמודות לייבוא"): its sections, the small tables inside them, and
// the fields' place in them. `fixed` = "ערך קבוע לכל בתי הספר" (+): one value for every row, or only
// for the rows whose cell is empty when a column is mapped too. `fromDirectory` = "השלם מהמאגר"
// can fill it (school_directory.COPY_FIELDS).
const IMPORT_LAYOUT = [
  { id: "school", title: "פרטי בית הספר", column: "main", columns: 2 },
  { id: "service", title: "פרטי ליווי", column: "side", tables: [{
    id: "liaison", requiredOneOf: "advisors",
    note: "יועץ מלווה: חובה לבחור עמודה (או ערך קבוע) לפחות לסוג אחד — רק לסוגים שיש בקובץ.",
    rows: [{ id: "gefen", label: "גפן" }, { id: "current", label: "שוטף" }, { id: "district", label: "מחוז" }],
    cols: [{ id: "advisor", label: "יועץ מלווה" }, { id: "allocation", label: "הקצאת פגישות" }, { id: "duration", label: "זמן לפגישה" }],
  }] },
  { id: "contacts", title: "אנשי קשר", column: "main", tables: [
    { id: "contacts", rows: [{ id: "principal", label: "מנהל/ת" }, { id: "secretary", label: "מנהלנ/ית" }, { id: "finance", label: "אחראי/ת כספים" }],
      cols: [{ id: "name", label: "שם" }, { id: "phone", label: "טלפון" }, { id: "email", label: "מייל" }] },
    { id: "contacts_chativa", collapsible: 'אנשי קשר נפרדים לחט"ב (בית ספר שש-שנתי)',
      note: 'ממלאים רק לבית ספר שש-שנתי (תיכון + חטיבת ביניים) שבו לחטיבת הביניים יש מנהל/ת, מנהלנ/ית או אחראי/ת כספים משלה. אם אותו אדם אחראי על שתי החטיבות — משאירים ריק.',
      rows: [{ id: "principal", label: 'מנהל/ת חט"ב' }, { id: "secretary", label: 'מנהלנ/ית חט"ב' }, { id: "finance", label: 'אחראי/ת כספים חט"ב' }],
      cols: [{ id: "name", label: "שם" }, { id: "phone", label: "טלפון" }, { id: "email", label: "מייל" }] },
  ] },
  { id: "notes", title: "הערות", column: "side" },
  { id: "coordinators", title: "מתאמי פגישות", column: "side",
    help: {
      title: "מתאמי פגישות — איך זה עובד?",
      lines: [
        "בכל שורה בוחרים מי מבית הספר יקבל את הבקשות לקביעת פגישה — לכל סוג פגישה בנפרד (גפן / שוטף / מחוז). הבחירה היא לפי תפקיד: מנהל/ת, מנהלנ/ית או אחראי/ת כספים.",
        "כדי שהמערכת תזהה בוודאות מי זה, אפשר לבחור עד 3 עמודות. היא מזהה לפי שם התפקיד, מייל, שם מלא או טלפון (כפי שהם מופיעים באזור \"אנשי קשר\" של אותה שורה). קודם נבדקת עדיפות 1; אם התא שם ריק — עדיפות 2, ואחריה 3.",
        "לדוגמה: רוצים שהמנהלנית תתאם את פגישות הגפן? בשורה \"גפן\" בוחרים בעדיפות 1 את העמודה עם המייל של המנהלנית, בעדיפות 2 את העמודה עם הטלפון שלה, ובעדיפות 3 את העמודה עם השם שלה.",
        "אותו תפקיד בכל בתי הספר? לוחצים על + בסוף השורה ובוחרים אותו פעם אחת לכולם.",
        "אין צורך למלא סוג פגישה שאין בקובץ.",
      ],
    },
    tables: [
    { id: "coordinators", ranked: 3, rowHeader: "סוג פגישה" },
    { id: "coordinators_six", ranked: 3, rowHeader: "סוג פגישה", collapsible: "מתאמים נפרדים לכל חטיבה (בית ספר שש-שנתי)",
      note: 'רק לבית ספר שש-שנתי (תיכון + חטיבת ביניים) שבו לכל חטיבה מתאם/ת פגישות אחר/ת. אם משאירים ריק — גם בשש-שנתי נלקח מה שנבחר ב"גפן" / "שוטף" למעלה.' },
  ] },
];
const COORDINATOR_FIXED_ROLES = [
  { value: "principal", label: "מנהל/ת" },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "finance_contact", label: "אחראי/ת כספים" },
];
const COORDINATOR_FIXED_ROLES_SPLIT = [
  ...COORDINATOR_FIXED_ROLES,
  { value: "principal_chativa", label: 'מנהל/ת חט"ב' },
  { value: "secretary_chativa", label: 'מנהלנ/ית חט"ב' },
  { value: "finance_contact_chativa", label: 'אחראי/ת כספים חט"ב' },
];
const withoutOther = (opts) => opts.filter(o => o.value && o.value !== "other" && o.value !== PROFILE_OTHER && o.value !== MINISTRY_STAGE_OTHER).map(({ value, label }) => ({ value, label }));
const CONTACT_PREFIX = { principal: "principal", secretary: "secretary", finance: "finance_contact" };
const IMPORT_FIELD_EXTRAS = {
  ...Object.fromEntries(["name", "symbol", "city", "authority", "ministry_stage", "stage", "finance_software", "address", "district", "school_phone",
    "education_authority", "sector", "supervision", "grade_levels", "study_days", "student_count", ...PROFILE_SELECT_KEYS, "founded_year"]
    .map(k => [k, { section: "school" }])),
  ministry_stage: { section: "school", fixed: { kind: "select", options: withoutOther(MINISTRY_STAGE_OPTIONS) } },
  stage: { section: "school", fixed: { kind: "select", options: withoutOther(SCHOOL_STAGE_OPTIONS) } },
  finance_software: { section: "school", fixed: { kind: "select", options: withoutOther(FINANCE_SOFTWARE_OPTIONS) } },
  district: { section: "school", fixed: { kind: "select", options: DISTRICT_OPTIONS.map(d => ({ value: d, label: d })) } },
  sector: { section: "school", fixed: { kind: "select", options: withoutOther(SECTOR_OPTIONS) } },
  supervision: { section: "school", fixed: { kind: "select", options: withoutOther(SUPERVISION_OPTIONS) } },
  ...Object.fromEntries(PROFILE_SELECT_KEYS.map(k => [k, { section: "school", fixed: { kind: "select", options: withoutOther(profileOptions(k)) } }])),
  service_type: { section: "service", fixed: { kind: "select", options: SERVICE_TYPE_OPTIONS } },
  client_status: { section: "service", fixed: { kind: "select", options: CLIENT_STATUS_OPTIONS } },
  ...Object.fromEntries(["gefen", "current", "district"].flatMap(t => [
    [`advisor_${t}`, { section: "service", table: "liaison", row: t, col: "advisor", fixed: { kind: "users" } }],
    [`meeting_allocation_${t}`, { section: "service", table: "liaison", row: t, col: "allocation", fixed: { kind: "number" } }],
    [`meeting_duration_${t}`, { section: "service", table: "liaison", row: t, col: "duration", fixed: { kind: "duration" } }],
  ])),
  ...Object.fromEntries(Object.entries(CONTACT_PREFIX).flatMap(([row, prefix]) => ["name", "phone", "email"].flatMap(col => [
    [`${prefix}_${col}`, { section: "contacts", table: "contacts", row, col }],
    [`${prefix}_chativa_${col}`, { section: "contacts", table: "contacts_chativa", row, col }],
  ]))),
  coordinator_gefen:            { rowLabel: "גפן" },
  coordinator_gefen_tichon:     { rowLabel: "גפן — תיכון", split: true },
  coordinator_gefen_beinayim:   { rowLabel: 'גפן — חט"ב', split: true },
  coordinator_current:          { rowLabel: "שוטף" },
  coordinator_current_tichon:   { rowLabel: "שוטף — תיכון", split: true },
  coordinator_current_beinayim: { rowLabel: 'שוטף — חט"ב', split: true },
  coordinator_district:         { rowLabel: "מחוז" },
  general_notes: { section: "notes" },
};
const IMPORT_FROM_DIRECTORY = new Set(["name", "city", "address", "school_phone", "principal_name", "district", "authority", "ministry_stage",
  "education_authority", "supervision", "sector", "grade_levels", "study_days", ...PROFILE_SELECT_KEYS, "founded_year"]);
const IMPORT_FIELD_CONFIG = IMPORT_FIELDS_BASE.map(f => {
  const extra = IMPORT_FIELD_EXTRAS[f.key] || {};
  const field = { ...f, ...extra, fromDirectory: IMPORT_FROM_DIRECTORY.has(f.key) };
  if (f.key.startsWith("coordinator_")) {
    Object.assign(field, { section: "coordinators", table: extra.split ? "coordinators_six" : "coordinators",
      fixed: { kind: "role", options: extra.split ? COORDINATOR_FIXED_ROLES_SPLIT : COORDINATOR_FIXED_ROLES } });
  }
  return field;
});

const USER_IMPORT_FIELD_CONFIG = [
  { key: "email",       label: "אימייל",         required: true },
  { key: "full_name",   label: "שם מלא",         required: true },
  { key: "role",        label: "תפקיד",          required: false, hint: "יועץ / מנהל / בעלים — ברירת מחדל: יועץ" },
  { key: "work_phone",  label: "טלפון עבודה",    required: false, hint: "10 ספרות המתחילות ב-05" },
];

// ---------------------------------------------------------------------------
// Excel-import recognition for closed-vocabulary columns.
// Every matcher returns { value, status }: "ok" = recognized (or the cell is
// empty / an error) | "none" = the cell holds something we could not map with
// confidence — raised in the interactive problems modal. Empty is never a problem.
// ---------------------------------------------------------------------------

// A cell that carries no real value: blank, an Excel formula error (#N/A, #REF!,
// #VALUE!, …), the literal words n/a / null / none, or a lone dash. Treated as
// "not filled in" for EVERY column. (A lone "0" is only treated as empty in the
// meeting-coordinator ranked fallback — handled there, not here.)
function isBlankOrError(v) {
  const t = String(v ?? "").trim();
  if (!t) return true;
  if (/^[-–—]+$/.test(t)) return true;
  if (["n/a", "na", "null", "none", "nan", "#value"].includes(t.toLowerCase())) return true;
  if (/^#[a-z0-9_/]*[!?]?$/i.test(t)) return true; // #N/A #REF! #NAME? #DIV/0! #GETTING_DATA …
  return false;
}

// Ordered-rules matcher: first rule whose token list hits the normalized key wins.
function matchClosed(raw, rules, emptyValue = "") {
  if (isBlankOrError(raw)) return { value: emptyValue, status: "ok" };
  const key = normFinanceKey(raw); // lowercase + strip spaces / punctuation / quotes
  if (!key) return { value: emptyValue, status: "ok" };
  for (const rule of rules) {
    if (rule.tokens.some(tok => key.includes(tok))) return { value: rule.value, status: "ok" };
  }
  return { value: emptyValue, status: "none" };
}

const STAGE_RULES = [
  { value: "tikkon",      tokens: ["עליונה", "חטע", "חטיבהעליונה", "תיכון", "תיכונית", "tichon", "tikon", "highschool"] },
  { value: "beinayim",    tokens: ["חטיבתביניים", "חטב", "ביניים", "beinayim", "middleschool"] },
  { value: "yesodi",      tokens: ["יסודי", "יסודית", "יסוד", "yesodi", "elementary", "primary"] },
  { value: "sheshshnati", tokens: ["שששנתי", "ששסנתי", "6שנתי", "שישנתי", "sheshshnati", "sixyear"] },
  { value: "other",       tokens: ["אחר", "אחרת", "other", "misc"] },
];
const matchStage = (raw) => matchClosed(raw, STAGE_RULES, "");

const DISTRICT_RULES = [
  { value: "תל-אביב",        tokens: ["תלאביב", "תל", "telaviv"] },
  { value: "צפון",            tokens: ["צפון", "צפוני", "north"] },
  { value: "דרום",            tokens: ["דרום", "דרומי", "south"] },
  { value: "ירושלים",         tokens: ["ירושלים", "ירושלם", "jerusalem"] },
  { value: "חיפה",            tokens: ["חיפה", "haifa"] },
  { value: "חינוך התיישבותי", tokens: ["התיישבותי", "חינוךהתיישבותי", "חנה", "התיישבות"] },
  { value: "חרדי",            tokens: ["חרדי", "חרדית", "מחוזחרדי"] },
  { value: "מרכז",            tokens: ["מרכז", "מרכזי", "center", "central"] },
];
const matchDistrict = (raw) => matchClosed(raw, DISTRICT_RULES, "");

const SECTOR_RULES = [
  { value: "יהודי",  tokens: ["יהוד", "jewish"] },
  { value: "ערבי",   tokens: ["ערב", "arab"] },
  { value: "צ'רקסי", tokens: ["צרקס", "circass"] },
  { value: "בדואי",  tokens: ["בדוא", "בדוו", "bedou"] },
  { value: "דרוזי",  tokens: ["דרוז", "druze", "druz"] },
];
const matchSector = (raw) => matchClosed(raw, SECTOR_RULES, "");

const SUPERVISION_RULES = [
  { value: "ממלכתי דתי", tokens: ["דתי", "ממד"] },
  { value: "ממלכתי",     tokens: ["ממלכתי", "ממלכתית", "state"] },
  { value: "חרדי",       tokens: ["חרדי", "חרדית", "עצמאי", "מעיין", "ביתיעקב", "חבד"] },
];
const matchSupervision = (raw) => matchClosed(raw, SUPERVISION_RULES, "");

// Service type needs a combo case (גפן + שוטף → gefen_current), so it isn't a plain ordered list.
const SVC_GEFEN = ["גפן", "gefen", "gefn"];
const SVC_CURRENT = ["שוטף", "שטף", "current", "shotef", "ongoing"];
const SVC_DISTRICT = ["מחוז", "מחוזי", "district", "machoz"];
function matchServiceType(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const key = normFinanceKey(raw);
  if (!key) return { value: null, status: "ok" };
  const hasG = SVC_GEFEN.some(t => key.includes(t));
  const hasC = SVC_CURRENT.some(t => key.includes(t));
  const hasD = SVC_DISTRICT.some(t => key.includes(t));
  if (hasG && hasC) return { value: "gefen_current", status: "ok" };
  if (hasG) return { value: "gefen", status: "ok" };
  if (hasC) return { value: "current", status: "ok" };
  if (hasD) return { value: "district", status: "ok" };
  return { value: null, status: "none" };
}

function matchClientStatus(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const key = normFinanceKey(raw);
  if (!key) return { value: null, status: "ok" };
  if ((key.includes("לא") && key.includes("פעיל")) || key.includes("inactive")) return { value: "inactive", status: "ok" };
  if (key.includes("פעיל") || key.includes("active")) return { value: "active", status: "ok" };
  if (key.includes("תהליך") || key.includes("הליך") || key.includes("בטיפול") || key.includes("inprogress") || key.includes("process")) return { value: "in_progress", status: "ok" };
  if (key.includes("עבר") || key.includes("לשעבר") || key.includes("ישן") || key.includes("former") || key.includes("past")) return { value: "former", status: "ok" };
  return { value: null, status: "none" };
}

const COORD_RULES = [
  { value: "secretary",       tokens: ["מנהלנ", "מזכיר", "מזכ", "secretary"] },
  { value: "finance_contact", tokens: ["כספים", "גזבר", "חשב", "הנהח", "הנהלתחשבונות", "finance", "bookkeep", "treasurer", "accountant"] },
  { value: "principal",       tokens: ["מנהל", "מנכ", "principal", "director", "headmaster"] },
];
// Role-word only. Returns "principal" | "secretary" | "finance_contact" | null.
const matchCoordinatorWord = (raw) => matchClosed(raw, COORD_RULES, null).value;

// Full coordinator resolution: role word first, then an exact identity match
// (name / email / phone) against THIS row's own imported contacts — including חט"ב variants,
// since a slot-specific column (e.g. "מתאם פגישות — שוטף חט\"ב") can only be resolved by word
// to the BASE role (a generic word like "מנהלנית" can't disambiguate base vs. חט"ב on its own),
// but CAN be resolved by identity (name/email/phone) to either, since those are unique per
// contact regardless of which slot column they were entered under.
// -> { role, via: "word" | "identity" } | null (unresolved → problems modal).
function resolveCoordinator(raw, school) {
  if (isBlankOrError(raw)) return null;
  const t = String(raw).trim();
  const byWord = matchCoordinatorWord(t);
  if (byWord) return { role: byWord, via: "word" };
  const recs = [
    { role: "principal",       name: school.principal_name,       email: school.principal_email,       phone: school.principal_phone },
    { role: "principal_chativa", name: school.principal_chativa_name, email: school.principal_chativa_email, phone: school.principal_chativa_phone },
    { role: "secretary",       name: school.secretary_name,       email: school.secretary_email,       phone: school.secretary_phone },
    { role: "secretary_chativa", name: school.secretary_chativa_name, email: school.secretary_chativa_email, phone: school.secretary_chativa_phone },
    { role: "finance_contact", name: school.finance_contact_name, email: school.finance_contact_email, phone: school.finance_contact_phone },
    { role: "finance_contact_chativa", name: school.finance_contact_chativa_name, email: school.finance_contact_chativa_email, phone: school.finance_contact_chativa_phone },
  ];
  const hits = new Set();
  if (t.includes("@")) {
    const k = normEmailKey(t);
    for (const r of recs) if (r.email && normEmailKey(r.email) === k) hits.add(r.role);
  } else {
    const digits = t.replace(/[\s\-()+.]/g, "");
    if (digits.length >= 9 && /^\d+$/.test(digits)) {
      const k = normPhoneKey(t);
      for (const r of recs) if (r.phone && normPhoneKey(r.phone) === k) hits.add(r.role);
    } else {
      const k = normNameKey(t);
      for (const r of recs) if (r.name && normNameKey(r.name) === k) hits.add(r.role);
    }
  }
  return hits.size === 1 ? { role: [...hits][0], via: "identity" } : null;
}

// --- list-valued columns: grade levels & study days -------------------------
const GRADE_BY_DIGIT = { "1": "א", "2": "ב", "3": "ג", "4": "ד", "5": "ה", "6": "ו", "7": "ז", "8": "ח", "9": "ט", "10": "י", "11": "יא", "12": "יב", "13": "יג", "14": "יד" };
function normGradeToken(tok) {
  const s = String(tok || "").replace(/כית(ות|ה)?/g, "").replace(/["'׳״]/g, "").replace(/\s+/g, "").trim();
  if (!s) return null;
  if (/^\d+$/.test(s)) return GRADE_BY_DIGIT[s] || null;
  return GRADE_ORDER.includes(s) ? s : null;
}
const DAY_ORDER = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const DAY_ALIASES = [
  { value: "sun", toks: ["א", "ראשון", "1", "sun"] },
  { value: "mon", toks: ["ב", "שני", "2", "mon"] },
  { value: "tue", toks: ["ג", "שלישי", "3", "tue"] },
  { value: "wed", toks: ["ד", "רביעי", "4", "wed"] },
  { value: "thu", toks: ["ה", "חמישי", "5", "thu"] },
  { value: "fri", toks: ["ו", "שישי", "6", "fri"] },
  { value: "sat", toks: ["ש", "שבת", "7", "sat"] },
];
function normDayToken(tok) {
  const s = String(tok || "").replace(/^יום/, "").replace(/["'׳״]/g, "").replace(/\s+/g, "").trim().toLowerCase();
  if (!s) return null;
  for (const d of DAY_ALIASES) if (d.toks.includes(s)) return d.value;
  return null;
}
function matchTokenList(raw, order, normTok) {
  if (isBlankOrError(raw)) return { value: [], status: "ok", unknown: [] };
  const out = [];
  const unknown = [];
  for (const p of String(raw).split(/[,;]/).map(s => s.trim()).filter(Boolean)) {
    const rm = p.match(/^(.+?)\s*(?:-|–|—|עד)\s*(.+)$/);
    if (rm) {
      const a = normTok(rm[1]);
      const b = normTok(rm[2]);
      const ia = a ? order.indexOf(a) : -1;
      const ib = b ? order.indexOf(b) : -1;
      if (ia !== -1 && ib !== -1) {
        const [lo, hi] = ia <= ib ? [ia, ib] : [ib, ia];
        out.push(...order.slice(lo, hi + 1));
        continue;
      }
      unknown.push(p);
      continue;
    }
    const v = normTok(p);
    if (v) out.push(v); else unknown.push(p);
  }
  const value = [...new Set(out)].sort((x, y) => order.indexOf(x) - order.indexOf(y));
  return { value, status: unknown.length > 0 ? "none" : "ok", unknown };
}
const matchGradeLevels = (raw) => matchTokenList(raw, GRADE_ORDER, normGradeToken);
const matchStudyDays = (raw) => matchTokenList(raw, DAY_ORDER, normDayToken);

// --- numeric columns: meeting allocation (count) & duration (minutes) -------
function matchMeetingAllocation(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const s = String(raw).replace(/[^\d.,]/g, "").replace(/,/g, ".");
  const n = parseFloat(s);
  return Number.isFinite(n) ? { value: n, status: "ok" } : { value: null, status: "none" };
}
// Flexible: "90" · "1:30" · "1.5" / "1.5 שעות" · "45 דק'" · "2 שעות" · "שעה וחצי" · "חצי שעה" · "שעתיים"
function matchMeetingDuration(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const key = String(raw).replace(/\s+/g, "");
  const ok = (v) => (v > 0 ? { value: Math.round(v), status: "ok" } : { value: null, status: "none" });
  const hm = key.match(/^(\d{1,2}):(\d{1,2})$/);
  if (hm) return ok((+hm[1]) * 60 + (+hm[2]));
  if (key === "שעה") return { value: 60, status: "ok" };
  if (key === "שעתיים") return { value: 120, status: "ok" };
  if (key.includes("חצישעה")) return { value: 30, status: "ok" };
  const frac = key.includes("שלושתרבעי") ? 0.75 : key.includes("וחצי") ? 0.5 : key.includes("ורבע") ? 0.25 : 0;
  const hasHourWord = /שע(ה|ות|תיים)/.test(key);
  const hasMinWord = key.includes("דק");
  if (hasHourWord) {
    const h = key.match(/(\d+(?:[.,]\d+)?)/);
    let hours = h ? parseFloat(h[1].replace(",", ".")) : (key.includes("שעתיים") ? 2 : 1);
    hours += frac;
    let mins = 0;
    const mm = key.match(/(\d+)דק/);
    if (mm) mins = +mm[1];
    return ok(hours * 60 + mins);
  }
  if (hasMinWord) {
    const mm = key.match(/(\d+)/);
    if (mm) return ok(+mm[1]);
  }
  if (/^\d+[.,]\d+$/.test(key)) return ok(parseFloat(key.replace(",", ".")) * 60);
  if (/^\d+$/.test(key)) {
    const n = +key;
    if (n >= 15 && n <= 600 && n % 5 === 0) return { value: n, status: "ok" };
    return { value: null, status: "none" }; // bare small integer (e.g. "2") — hours or minutes? ask
  }
  return { value: null, status: "none" };
}

// Finance-software column (Excel import). Strip every space/dash/punctuation, then
// substring-match against a generous alias list per canonical value. A value that
// is present but matches 0 aliases — or matches 2+ — is treated as "unrecognized"
// and raised in the interactive problems modal (an empty cell is fine).
const FINANCE_SOFTWARE_ALIASES = {
  kesafim2000: ["כספים2000", "כספים", "כספי2000", "כספיים2000", "כספיםאלפיים", "תוכנתכספים", "kesafim2000", "kesafim", "ksafim2000", "ksafim", "caspim2000", "2000"],
  payscool: ["פייסקול", "פיסקול", "פייסקל", "פייסכול", "פייסקולתשלומים", "payscool", "payscol", "payschool", "payskool", "payscul", "pyscool", "paycool"],
  schoolcash: ["סקולקאש", "סקולקש", "סקולכאש", "סקולק", "סקולקאשאונליין", "schoolcash", "scoolcash", "schoolcach", "skoolcash", "schoolkash", "schoolcashonline"],
};

function normFinanceKey(raw) {
  return String(raw || "").toLowerCase().replace(/[\s\-_.,'"׳״()/\\]+/g, "");
}

// -> { value, status }. status: "ok" (matched, or empty) | "none" (present but not confidently recognized).
function matchFinanceSoftware(raw) {
  const key = normFinanceKey(raw);
  if (!key) return { value: "", status: "ok" };
  if (key === "אחר" || key === "other") return { value: "other", status: "ok" };
  const hits = Object.entries(FINANCE_SOFTWARE_ALIASES)
    .filter(([, aliases]) => aliases.some(a => key.includes(a)))
    .map(([value]) => value);
  if (hits.length === 1) return { value: hits[0], status: "ok" };
  return { value: "", status: "none" };
}

// Kept for any non-import caller; import uses matchFinanceSoftware.
function normalizeFinanceSoftware(raw) {
  return matchFinanceSoftware(raw).value;
}

function normalizeRole(raw) {
  const t = String(raw || "").trim().toLowerCase();
  if (t.includes("בעלים") || t === "owner") return "owner";
  if (t.includes("מנהל") || t === "manager") return "manager";
  return "advisor";
}

// ---------------------------------------------------------------------------
// Advisor-cell matching for the school Excel import.
// A "יועץ מלווה [גפן/שוטף/מחוז]" cell may contain one or more system users,
// identified by an EXACT match on full name, email, or phone — separated by
// a comma/semicolon, or (best effort) glued together with no separator.
// ---------------------------------------------------------------------------
// An import cell that carries nothing (an update never sends it — it would erase the card's value).
const isEmptyImportValue = (v) =>
  v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0)
  || (typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0);

const normNameKey = (s) => String(s || "").replace(/ /g, " ").replace(/\s+/g, " ").trim().toLowerCase();
const normEmailKey = (s) => String(s || "").replace(/\s+/g, "").trim().toLowerCase();
function normPhoneKey(s) {
  let d = String(s || "").replace(/\D/g, "");
  if (/^972\d{9}$/.test(d)) d = "0" + d.slice(3);
  return d;
}
const EMAIL_RE = /[^\s,;]+@[^\s,;]+\.[^\s,;]+/g;
const PHONE_RE = /(?:\+?972[-\s]?|0)\d(?:[-\s]?\d){7,9}/g;

// Build lookup maps { key -> [userId, ...] } so name/email/phone collisions surface as "ambiguous".
function buildUserMatchIndex(users) {
  const byName = new Map();
  const byEmail = new Map();
  const byPhone = new Map();
  let maxNameWords = 1;
  const push = (map, key, id) => {
    if (!key) return;
    const arr = map.get(key);
    if (arr) { if (!arr.includes(id)) arr.push(id); } else map.set(key, [id]);
  };
  for (const u of users || []) {
    const nk = normNameKey(u.full_name);
    if (nk) { push(byName, nk, u.id); maxNameWords = Math.max(maxNameWords, nk.split(" ").length); }
    push(byEmail, normEmailKey(u.email), u.id);
    const pk = normPhoneKey(u.work_phone);
    if (pk.length >= 9) push(byPhone, pk, u.id);
  }
  return { byName, byEmail, byPhone, maxNameWords: Math.min(maxNameWords, 6) };
}

// Classify + look up a single already-isolated token. Returns { status, ids }.
function matchAdvisorToken(token, idx) {
  const t = String(token || "").trim();
  if (!t) return { status: "none", ids: [] };
  let hit;
  if (t.includes("@")) hit = idx.byEmail.get(normEmailKey(t));
  else {
    const digits = t.replace(/[\s\-()+.]/g, "");
    if (digits.length >= 9 && /^\d+$/.test(digits)) hit = idx.byPhone.get(normPhoneKey(t));
    else hit = idx.byName.get(normNameKey(t));
  }
  if (!hit || hit.length === 0) return { status: "none", ids: [] };
  if (hit.length === 1) return { status: "ok", ids: [hit[0]] };
  return { status: "ambiguous", ids: hit.slice() };
}

// Best-effort split of a separator-less part that did not match as a whole:
// peel emails/phones, then greedily partition the remaining words against known
// full names (longest match first). Only succeeds if the ENTIRE part is consumed.
function smartSplitPart(part, idx) {
  let rest = ` ${part} `;
  const ids = [];
  const problems = [];
  for (const re of [EMAIL_RE, PHONE_RE]) {
    const found = rest.match(re) || [];
    for (const frag of found) {
      const m = matchAdvisorToken(frag, idx);
      if (m.status === "ok") { ids.push(m.ids[0]); rest = rest.replace(frag, " "); }
      else if (m.status === "ambiguous") { problems.push({ kind: "advisor_ambiguous", token: frag.trim(), candidateIds: m.ids }); rest = rest.replace(frag, " "); }
    }
  }
  const words = rest.replace(/\s+/g, " ").trim().split(" ").filter(Boolean);
  let i = 0;
  let ok = true;
  while (i < words.length) {
    let matched = false;
    for (let take = Math.min(idx.maxNameWords, words.length - i); take >= 1; take--) {
      const cand = words.slice(i, i + take).join(" ");
      const hit = idx.byName.get(normNameKey(cand));
      if (hit && hit.length === 1) { ids.push(hit[0]); i += take; matched = true; break; }
      if (hit && hit.length > 1) { problems.push({ kind: "advisor_ambiguous", token: cand, candidateIds: hit.slice() }); i += take; matched = true; break; }
    }
    if (!matched) { ok = false; break; }
  }
  if (ok && ids.length + problems.length >= 1) return { ids, problems };
  return { ids: [], problems: [{ kind: "advisor_unresolved", token: String(part).trim() }] };
}

// Resolve a whole advisor cell -> { ids: [unique userId...], problems: [...] }.
function resolveAdvisorCell(rawCell, idx) {
  const raw = String(rawCell || "").replace(/ /g, " ").trim();
  if (!raw) return { ids: [], problems: [] };
  const parts = raw.split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
  const ids = [];
  const problems = [];
  for (const part of parts) {
    const m = matchAdvisorToken(part, idx);
    if (m.status === "ok") { ids.push(m.ids[0]); continue; }
    if (m.status === "ambiguous") { problems.push({ kind: "advisor_ambiguous", token: part, candidateIds: m.ids }); continue; }
    const s = smartSplitPart(part, idx);
    ids.push(...s.ids);
    problems.push(...s.problems);
  }
  return { ids: [...new Set(ids)], problems };
}

function RestoreSuccessModal({ schoolName, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm" role="dialog" aria-modal="true" aria-labelledby="restore-modal-title">
      <div ref={ref} onKeyDown={handleKeyDown} className="bg-white rounded-2xl shadow-2xl w-full max-w-md mx-4 p-6 flex flex-col gap-4 text-right" dir="rtl">
        <div className="flex items-center gap-3">
          <span className="text-2xl" aria-hidden="true">✅</span>
          <h2 id="restore-modal-title" className="text-lg font-bold text-slate-900">בית הספר שוחזר בהצלחה</h2>
        </div>
        <p className="text-sm text-slate-700 leading-relaxed">
          בית הספר <span className="font-semibold">{schoolName}</span> שוחזר בהצלחה ומופיע כעת ברשימת בתי הספר הפעילים.
        </p>
        <div className="flex justify-end pt-1">
          <button
            onClick={onClose}
            className="px-6 py-2 rounded-xl text-sm font-semibold bg-emerald-100 text-emerald-800 hover:bg-emerald-200 transition-colors"
            autoFocus
          >
            אישור
          </button>
        </div>
      </div>
    </div>
  );
}

function AddUserModal({
  inviteForm, setInviteForm, myRole, inviteUser, inviting, inviteMsg, WORK_PHONE_REGEX,
  userImportRef, handleUserImport, importingUsers, userImportProgressMsg, userImportResult,
  onClose,
}) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" role="dialog" aria-modal="true" aria-labelledby="add-user-modal-title">
      <div ref={ref} onKeyDown={handleKeyDown} className="bg-white rounded-2xl shadow-2xl w-full max-w-[76.8rem] p-6 flex flex-col gap-4 text-right max-h-[90vh] overflow-y-auto" dir="rtl">
        <div className="flex items-center justify-between gap-4">
          <h2 id="add-user-modal-title" className="text-lg font-bold text-slate-900">הזמן משתמש חדש</h2>
          <div className="flex items-center gap-2 flex-shrink-0">
            <input ref={userImportRef} type="file" accept=".xlsx,.xls" className="hidden" onChange={handleUserImport} aria-label="ייבוא משתמשים מאקסל" />
            <button onClick={() => userImportRef.current?.click()} disabled={importingUsers} className="btn-ghost text-sm px-4 py-2">
              {importingUsers ? (userImportProgressMsg || "מייבא...") : "ייבוא מאקסל"}
            </button>
            <button
              onClick={onClose}
              aria-label="סגור"
              className="p-2 rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors"
            >
              <svg aria-hidden="true" className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
        </div>

        {userImportResult && (
          <div className={`glass-card rounded-xl p-4 border ${userImportResult.errors.length > 0 ? "border-orange-200" : "border-green-200"}`}>
            <p className="font-medium text-slate-800 text-sm">
              {userImportResult.imported > 0 ? `הוזמנו ${userImportResult.imported} משתמשים בהצלחה` : "לא הוזמנו משתמשים"}
              {userImportResult.errors.length > 0 && ` · ${userImportResult.errors.length} שגיאות`}
            </p>
            {userImportResult.errors.map((e, i) => <p key={i} className="text-red-500 text-xs mt-1">{e}</p>)}
          </div>
        )}

        <div className="grid grid-cols-6 gap-4 items-end">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="invite-name" className="text-xs text-slate-800">שם מלא *</label>
            <input id="invite-name" className="input-field" value={inviteForm.full_name}
              onChange={e => setInviteForm(p => ({ ...p, full_name: e.target.value }))} placeholder="שם מלא" />
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="invite-email" className="text-xs text-slate-800">אימייל *</label>
            <input id="invite-email" className="input-field" type="email" dir="ltr" value={inviteForm.email}
              onChange={e => setInviteForm(p => ({ ...p, email: e.target.value }))} placeholder="user@example.com" />
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="invite-phone" className="text-xs text-slate-800">טלפון עבודה</label>
            <input id="invite-phone" className="input-field" type="tel" inputMode="numeric" dir="ltr"
              value={inviteForm.work_phone}
              onChange={e => setInviteForm(p => ({ ...p, work_phone: e.target.value.replace(/\D/g, "").slice(0, 10) }))}
              maxLength={10} />
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="invite-role" className="text-xs text-slate-800">תפקיד</label>
            <select id="invite-role" className="input-field text-sm" value={inviteForm.role}
              onChange={e => setInviteForm(p => ({ ...p, role: e.target.value }))}>
              <option value="advisor">יועץ</option>
              <option value="manager">מנהל</option>
              {myRole === "owner" && <option value="owner">בעלים</option>}
            </select>
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="text-xs text-slate-800">תחומי ידע</span>
            <MultiSelectChips neutral checkIcon options={DOMAIN_OPTIONS}
              selected={inviteForm.control_domains}
              onChange={v => setInviteForm(p => ({
                ...p,
                control_domains: v,
                control_domain_levels: Object.fromEntries(Object.entries(p.control_domain_levels).filter(([d]) => v.includes(d))),
              }))}
              placeholder="בחר תחומים"
              title={inviteForm.full_name ? `תחומי ידע - ${inviteForm.full_name}` : "תחומי ידע"}
              levels levelOptions={DOMAIN_LEVEL_OPTIONS}
              levelValues={inviteForm.control_domain_levels}
              onLevelChange={(d, lvl) => setInviteForm(p => {
                const next = { ...p.control_domain_levels };
                if (lvl) next[d] = lvl;
                else delete next[d];
                return { ...p, control_domain_levels: next };
              })}
              invalidLevelValues={inviteForm.control_domains.filter(d => !inviteForm.control_domain_levels[d])} />
          </div>
          <button onClick={inviteUser} disabled={!inviteForm.email || !inviteForm.full_name || inviting || (inviteForm.work_phone && !WORK_PHONE_REGEX.test(inviteForm.work_phone))} className="btn-blue text-sm px-5 py-2">
            {inviting ? "שולח..." : "שלח הזמנה"}
          </button>
        </div>
        {inviteForm.work_phone && !WORK_PHONE_REGEX.test(inviteForm.work_phone) && (
          <p role="alert" className="text-xs text-red-500">יש להזין 10 ספרות המתחילות ב-05</p>
        )}
        {inviteMsg && (
          <div>
            <span className={`text-sm ${inviteMsg.includes("שגיאה") ? "text-red-500" : "text-green-600"}`}>{inviteMsg}</span>
          </div>
        )}
      </div>
    </div>
  );
}

function UnsavedChangesModal({ onSave, onDiscard, onCancel, saving }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="unsaved-changes-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-lg flex flex-col gap-5"
      >
        <div>
          <h2 id="unsaved-changes-title" className="font-bold text-slate-900 text-lg">שינויים שלא נשמרו</h2>
          <p className="text-sm text-slate-500 mt-1 leading-relaxed">
            ביצעת שינויים שטרם נשמרו. האם לשמור לפני היציאה?
          </p>
        </div>
        <div className="flex flex-row gap-2">
          <button onClick={onSave} disabled={saving}
            className="flex-1 whitespace-nowrap text-sm px-5 py-2.5 rounded-xl font-semibold text-white transition-colors"
            style={{ background: "#16a34a" }}>
            {saving ? "שומר..." : "שמור שינויים"}
          </button>
          <button onClick={onDiscard} disabled={saving}
            className="flex-1 whitespace-nowrap text-sm px-5 py-2.5 rounded-xl font-semibold text-white transition-colors"
            style={{ background: "#dc2626" }}>
            אל תשמור
          </button>
          <button onClick={onCancel} disabled={saving} className="flex-1 whitespace-nowrap btn-ghost text-sm px-5 py-2.5">
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

const OVERRIDE_STATE_LABEL = {
  true:  "מורשה תמיד",
  false: "חסום תמיד",
  null:  "ברירת מחדל",
};

function UserPermissionsModal({ user, permDefaults, overrides, loading, saving, onSave, onClose, viewerIsOwner }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const roleLabel = { manager: "מנהל", advisor: "יועץ" }[user.role] ?? user.role;

  // Local pending state — only sent to backend on "שמור שינויים"
  const [localOverrides, setLocalOverrides] = useState(() => ({ ...overrides }));
  const [isSavingAll, setIsSavingAll] = useState(false);
  const prevLoadingRef = useRef(loading);

  // Sync localOverrides once the initial load completes
  useEffect(() => {
    if (prevLoadingRef.current && !loading) {
      setLocalOverrides({ ...overrides });
    }
    prevLoadingRef.current = loading;
  }, [loading, overrides]);

  function hasPendingChanges() {
    const keys = new Set([...Object.keys(localOverrides), ...Object.keys(overrides)]);
    for (const k of keys) {
      if (localOverrides[k] !== overrides[k]) return true;
    }
    return false;
  }
  const dirty = hasPendingChanges();

  function setLocalPerm(perm, value) {
    setLocalOverrides(prev => {
      const next = { ...prev };
      if (value === null) delete next[perm];
      else next[perm] = value;
      // Editing org settings implies viewing them, and no view means no edit.
      const effective = (p) => (p in next ? next[p] : permDefaults[p]?.[user.role]);
      if (perm === "can_edit_org_settings" && effective("can_edit_org_settings") === true && effective("can_view_org_settings") !== true) {
        next.can_view_org_settings = true;
      }
      if (perm === "can_view_org_settings" && effective("can_view_org_settings") === false && effective("can_edit_org_settings") === true) {
        next.can_edit_org_settings = false;
      }
      return next;
    });
  }

  function resetAll() {
    setLocalOverrides({});
  }

  async function handleSave() {
    setIsSavingAll(true);
    const keys = new Set([...Object.keys(localOverrides), ...Object.keys(overrides)]);
    const promises = [];
    for (const perm of keys) {
      const newVal = localOverrides[perm];
      const oldVal = overrides[perm];
      if (newVal !== oldVal) {
        promises.push(onSave(perm, newVal !== undefined ? newVal : null));
      }
    }
    await Promise.all(promises);
    setIsSavingAll(false);
    onClose();
  }

  const hasLocalOverrides = Object.keys(localOverrides).length > 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="uperm-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg mx-4 max-h-[90vh] flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="uperm-title" className="font-bold text-black">הרשאות אישיות — {user.full_name || user.email}</h2>
          <button onClick={onClose} aria-label="סגור" className="p-1.5 rounded-lg hover:bg-slate-100 transition-colors text-slate-400">
            <svg aria-hidden="true" className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Body */}
        <div className="overflow-y-auto flex-1 px-6 py-4">
          {loading ? (
            <div role="status" aria-label="טוען הרשאות" className="flex justify-center py-10">
              <div aria-hidden="true" className="spinner w-7 h-7" />
            </div>
          ) : (
            <>
              <p className="text-xs text-slate-500 mb-4">
                שורות המסומנות בכחול הוגדרו בהתאמה אישית ושונות מברירת המחדל של תפקיד {roleLabel}.
              </p>
              <div className="divide-y divide-slate-100">
                {Object.entries(permDefaults)
                  .filter(([perm]) => !(user.role === "advisor" && ADVISOR_NA_PERMS.has(perm)))
                  .filter(([perm]) => !(user.role === "manager" && MANAGER_NA_PERMS.has(perm)))
                  .filter(([perm]) => viewerIsOwner || !OWNER_GRANT_PERMS.has(perm))
                  .map(([perm, data]) => {
                    const currentOverride = localOverrides[perm]; // true | false | undefined
                    const isCustom = currentOverride !== undefined;
                    const defaultVal = data[user.role];

                    const noClass = isCustom
                      ? (currentOverride === false ? "bg-red-500 text-white" : "bg-white text-slate-400 hover:bg-slate-50")
                      : (defaultVal === false ? "bg-red-50 text-red-300" : "bg-white text-slate-400 hover:bg-slate-50");

                    const yesClass = isCustom
                      ? (currentOverride === true ? "bg-green-500 text-white" : "bg-white text-slate-400 hover:bg-slate-50")
                      : (defaultVal === true ? "bg-green-50 text-green-400" : "bg-white text-slate-400 hover:bg-slate-50");

                    return (
                      <div key={perm} className={`py-3 flex items-center justify-between gap-4 rounded-lg px-2 -mx-2 transition-colors ${isCustom ? "bg-blue-100" : ""}`}>
                        <div>
                          <p className="text-sm font-medium text-black">{data.label}</p>
                          {PERM_NOTES[perm] && <p className="text-xs text-slate-500 mt-0.5">{PERM_NOTES[perm]}</p>}
                        </div>
                        <div
                          role="group"
                          aria-label={data.label}
                          className={`inline-flex rounded-lg border border-slate-200 overflow-hidden text-xs font-semibold flex-shrink-0 ${isSavingAll ? "opacity-50 pointer-events-none" : ""}`}
                          style={{ direction: "ltr" }}
                        >
                          <button
                            onClick={() => setLocalPerm(perm, (currentOverride === false || defaultVal === false) ? null : false)}
                            aria-pressed={currentOverride === false}
                            className={`px-3 py-1.5 transition-colors focus:outline-none ${noClass}`}
                          >לא</button>
                          <button
                            onClick={() => setLocalPerm(perm, (currentOverride === true || defaultVal === true) ? null : true)}
                            aria-pressed={currentOverride === true}
                            className={`px-3 py-1.5 border-r border-slate-200 transition-colors focus:outline-none ${yesClass}`}
                          >כן</button>
                        </div>
                      </div>
                    );
                  })}
              </div>
            </>
          )}
        </div>

        <div className="px-6 py-4 border-t border-slate-100 flex items-center justify-between">
          {hasLocalOverrides ? (
            <button onClick={resetAll} className="text-sm text-slate-500 hover:text-red-600 transition-colors">
              איפוס הכל לברירת מחדל
            </button>
          ) : <span />}
          <div className="flex items-center gap-3">
            {dirty && (
              <button
                onClick={handleSave}
                disabled={isSavingAll}
                className="btn-primary px-5 py-2 text-sm disabled:opacity-50"
              >
                {isSavingAll ? "שומר..." : "שמור שינויים"}
              </button>
            )}
            <button onClick={onClose} className="btn-ghost px-5 py-2 text-sm">ביטול</button>
          </div>
        </div>
      </div>
    </div>
  );
}

const PERM_GROUPS = [
  {
    label: "בתי ספר",
    perms: ["can_view_school_card", "can_add_school", "can_delete_schools", "can_edit_school_directly", "can_request_school_update", "can_approve_update_requests", "can_delete_own_meetings", "can_delete_school_files"],
    advisorNA: new Set(["can_approve_update_requests"]),
  },
  {
    label: "משתמשים",
    perms: ["can_invite_users", "can_delete_users", "can_change_user_role", "can_manage_user_permissions", "can_manage_manager_permissions"],
    advisorNA: new Set(["can_invite_users", "can_delete_users", "can_change_user_role", "can_manage_user_permissions", "can_manage_manager_permissions"]),
  },
  {
    label: "חיובים",
    perms: ["can_view_billing", "can_manage_billing"],
    advisorNA: new Set(["can_view_billing", "can_manage_billing"]),
    ownerOnly: true,
  },
  {
    label: "פגישות",
    perms: ["can_edit_meeting_automations"],
    advisorNA: new Set(["can_edit_meeting_automations"]),
  },
  {
    label: "שיחות",
    perms: ["can_remove_call_from_school"],
    advisorNA: new Set(),
  },
  {
    label: "הגדרות ארגון",
    perms: ["can_view_org_settings", "can_edit_org_settings"],
    advisorNA: new Set(["can_view_org_settings", "can_edit_org_settings"]),
    ownerOnly: true,
  },
  {
    label: "פרטים אישיים",
    perms: ["can_edit_own_work_phone", "can_edit_own_knowledge_areas"],
    advisorNA: new Set(),
    // Managers/owners always edit their own profile directly — these gates apply to advisors only.
    managerNA: new Set(["can_edit_own_work_phone", "can_edit_own_knowledge_areas"]),
  },
];
const ADVISOR_NA_PERMS = new Set(PERM_GROUPS.flatMap(g => [...(g.advisorNA || [])]));
const MANAGER_NA_PERMS = new Set(PERM_GROUPS.flatMap(g => [...(g.managerNA || [])]));
// A short explanation under a permission's name (role defaults screen + per-user window).
const PERM_NOTES = {
  can_delete_school_files: "יועץ — רק קבצים שהוא העלה בעצמו. מנהל — כל קובץ שהעלו מנהל או יועץ, גם אם משתמש אחר העלה אותו, אך לא קובץ שהבעלים העלה.",
};
// Only the owner may grant these (role default or per-user) — the backend refuses anyone else.
const OWNER_GRANT_PERMS = new Set(["can_view_org_settings", "can_edit_org_settings"]);

// Controlled, debounced-save numeric/amount cell for the admin schools table. Replaces the
// old uncontrolled `defaultValue`/`onBlur` <input>: with row virtualization a row can unmount
// (scroll out of the window) before blur fires, which would silently drop an in-progress edit.
// Saves ~600ms after typing stops, and flushes immediately on blur and on unmount.
const AdminAutosaveInput = memo(function AdminAutosaveInput({
  value, onCommit, parse, format, className, ariaLabel, title, type = "text", inputMode,
  // Frameless cells (ADMIN_INPUT_CLS) show "—" when empty, like every other empty table cell —
  // otherwise an empty field is invisible until hovered.
  placeholder = "—",
}) {
  const toDisplay = format || ((v) => (v ?? ""));
  const [draft, setDraft] = useState(() => toDisplay(value));
  const focusedRef = useRef(false);
  const dirtyRef = useRef(false);
  const baselineRef = useRef(value ?? null);
  const draftRef = useRef(draft);
  draftRef.current = draft;

  // Pull external changes (server reformat, reload) into the field when the user isn't typing.
  useEffect(() => {
    if (focusedRef.current || dirtyRef.current) return;
    if ((value ?? null) !== baselineRef.current) {
      baselineRef.current = value ?? null;
      setDraft(toDisplay(value));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const commit = useCallback((raw) => {
    const parsed = parse ? parse(raw) : (raw === "" ? null : raw);
    if (parsed === baselineRef.current) return;
    baselineRef.current = parsed;
    onCommit(parsed);
  }, [parse, onCommit]);
  const commitRef = useRef(commit);
  commitRef.current = commit;
  const debouncedCommit = useDebouncedCallback(commit, 600);

  // Flush an in-progress edit if the row unmounts (virtualization recycle / tab switch)
  // before blur — but only if the user actually changed something.
  useEffect(() => () => { if (dirtyRef.current) commitRef.current(draftRef.current); }, []);

  return (
    <input
      type={type}
      inputMode={inputMode}
      value={draft}
      placeholder={placeholder}
      className={className}
      aria-label={ariaLabel}
      title={title}
      onFocus={() => { focusedRef.current = true; }}
      onChange={(e) => { dirtyRef.current = true; setDraft(e.target.value); debouncedCommit(e.target.value); }}
      onBlur={(e) => {
        focusedRef.current = false;
        debouncedCommit.cancel();
        commit(e.target.value);
        dirtyRef.current = false;
        if (format && parse) setDraft(format(parse(e.target.value)));
      }}
    />
  );
});

// Controlled edit-in-place notes textarea for the admin schools table. Commits on blur and,
// as a virtualization safety net, also on unmount if the text changed and blur never fired.
const AdminNotesTextarea = memo(function AdminNotesTextarea({ initialValue, onCommit, className, ariaLabel }) {
  const [draft, setDraft] = useState(initialValue || "");
  const draftRef = useRef(initialValue || "");
  const initialRef = useRef(initialValue || "");
  const doneRef = useRef(false);
  const onCommitRef = useRef(onCommit);
  onCommitRef.current = onCommit;

  const finish = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    onCommitRef.current(draftRef.current);
  }, []);

  useEffect(() => () => {
    if (!doneRef.current && draftRef.current !== initialRef.current) finish();
  }, [finish]);

  return (
    <label>
      <span className="sr-only">{ariaLabel}</span>
      <textarea
        autoFocus
        rows={2}
        className={className}
        value={draft}
        onChange={(e) => { setDraft(e.target.value); draftRef.current = e.target.value; }}
        onBlur={finish}
      />
    </label>
  );
});

const NUMERIC_ADMIN_FIELDS = new Set([
  "hours_ordered", "rate", "payment_received", "payment_requests_sent", "receipts_sent",
  "meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district",
]);

// One row of the admin schools table. Memoized: with virtualization only ~40 of these are
// mounted, and this keeps them from re-rendering when unrelated parent state changes.
// Wraps a column cell with the small bulk-select checkbox (ניהול → בתי ספר "עריכה מרובה").
// `eligible` columns are the only ones that ever render the checkbox — symbol/name (not part
// of ADMIN_DATA_COLUMNS/ADMIN_ALLOCATION_COLUMNS at all) and quarterly_notes never get one.
const BulkCell = memo(function BulkCell({ className, eligible, bulkEditMode, selected, onToggle, ariaLabel, children }) {
  const showCheckbox = eligible && bulkEditMode;
  return (
    <td className={`${className} ${showCheckbox ? "relative" : ""}`}>
      {showCheckbox && (
        <label className="absolute top-0.5 right-0.5 z-10 cursor-pointer">
          <span className="sr-only">{ariaLabel ? `בחר לעריכה מרובה: ${ariaLabel}` : "בחר תא לעריכה מרובה"}</span>
          <input type="checkbox" checked={selected} onChange={onToggle}
            className="w-3.5 h-3.5 rounded accent-blue-600 bg-white border border-slate-300" />
        </label>
      )}
      {children}
    </td>
  );
});

const SchoolRow = memo(function SchoolRow({
  school, yad, academicYear, visibleAdminColOrder,
  editingNotesKey, setEditingNotesKey, quarterlyForSchool, handlers,
  bulkEditMode, bulkSelection, users, loadingUsers,
}) {
  const rowKey = `${school.id}-${academicYear}`;
  const isBulkSelected = (key) => bulkSelection.field === key && bulkSelection.schoolIds.has(school.id);
  const toggleBulk = (key) => () => handlers.onToggleBulkCell(key, school.id);
  return (
    <tr className="group border-b border-slate-100 hover:bg-slate-50 transition-colors">
      <td className="px-5 py-3 border-l border-slate-100 bg-white group-hover:bg-slate-50 whitespace-nowrap"
        style={STICKY_ROW_FIRST_CELL_STYLE}>
        <Link to={`/school/${school.id}`} state={{ school }} className="font-semibold text-slate-900">
          {school.name}
        </Link>
      </td>
      {visibleAdminColOrder.map((key, i) => {
        const isLast = i === visibleAdminColOrder.length - 1;
        const tdClass = `px-4 py-2 text-slate-600 ${isLast ? "" : "border-l border-slate-100"}`;
        const colLabel = ADMIN_ALL_COLUMNS.find(c => c.key === key)?.label;
        const eligible = bulkFieldKind(key) !== null;
        const bc = (children) => (
          <BulkCell key={key} className={tdClass} eligible={eligible} bulkEditMode={bulkEditMode}
            selected={isBulkSelected(key)} onToggle={toggleBulk(key)} ariaLabel={colLabel}>
            {children}
          </BulkCell>
        );
        if (key === "symbol") return bc(<span className="font-mono">{school.symbol || "—"}</span>);
        if (key === "city") return bc(school.city || "—");
        if (key === "authority") return bc(school.authority || "—");
        if (key === "district") return bc(school.district || "—");
        if (key === "education_authority") return bc(
          <AdminAutosaveInput
            key={`${rowKey}-edu-auth`}
            type="text"
            value={school.education_authority ?? null}
            onCommit={v => handlers.onSaveSchoolField(school.id, "education_authority", v)}
            ariaLabel="רשות חינוך"
            className={`${ADMIN_INPUT_CLS} w-32`}
          />
        );
        if (key === "sector") return bc(
          <>
            <label htmlFor={`sector-${rowKey}`} className="sr-only">מגזר</label>
            <select id={`sector-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-24`}
              value={school.sector || ""}
              onChange={e => handlers.onSaveSchoolField(school.id, "sector", e.target.value || null)}>
              {SECTOR_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
              {school.sector && !SECTOR_OPTIONS.some(o => o.value === school.sector) && (
                <option value={school.sector}>{school.sector}</option>
              )}
            </select>
          </>
        );
        if (key === "client_status") return bc(
          <>
            <label htmlFor={`client-status-${rowKey}`} className="sr-only">סטטוס לקוח</label>
            <select id={`client-status-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-24`}
              value={yad.client_status || ""}
              onChange={e => handlers.onSaveField(school.id, "client_status", e.target.value || null)}>
              <option value="">בחר</option>
              {CLIENT_STATUS_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </>
        );
        if (key === "meeting_coordinator_slots" || key === "gefen_files_responsible_slots") {
          const lines = key === "meeting_coordinator_slots" ? meetingCoordinatorLines(school) : gefenFilesResponsibleLines(school);
          return bc(lines.length ? (
            <div className="flex flex-col gap-0.5 whitespace-nowrap">
              {lines.map((l, i) => (
                <div key={i} className={l.missingEmail ? "text-red-600 font-medium" : undefined}>{l.text}</div>
              ))}
            </div>
          ) : "—");
        }
        if (ADMIN_CONTACT_KEY_SET.has(key)) return bc(contactText(school, key) || "—");
        if (key === "finance_software") return bc(
          <>
            <label htmlFor={`fin-${rowKey}`} className="sr-only">תוכנת כספים</label>
            <select id={`fin-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-28`}
              value={school.finance_software || ""}
              onChange={e => handlers.onSaveSchoolField(school.id, "finance_software", e.target.value || null)}>
              <option value="">בחר</option>
              {FINANCE_SOFTWARE_OPTIONS.filter(o => o.value).map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            {school.finance_software === "other" && (
              <AdminAutosaveInput
                key={`${rowKey}-fin-other`}
                type="text"
                value={school.finance_software_other_text ?? null}
                onCommit={v => handlers.onSaveSchoolField(school.id, "finance_software_other_text", v)}
                ariaLabel="תוכנת כספים - אחר, פירוט"
                className={`${ADMIN_INPUT_CLS} w-28 mt-1`}
              />
            )}
          </>
        );
        if (key === "stage") return bc(accountsLabel(school, yad) || "—");
        if (PROFILE_SELECT_KEYS.includes(key)) {
          const label = colLabel;
          const otherKey = `${key}_other_text`;
          return bc(
            <>
              <label htmlFor={`${key}-${rowKey}`} className="sr-only">{label}</label>
              <select id={`${key}-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-32`}
                value={school[key] || ""}
                onChange={e => handlers.onSaveSchoolField(school.id, key, e.target.value || null)}>
                <option value="">בחר</option>
                {profileOptions(key).map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
              {school[key] === PROFILE_OTHER && (
                <AdminAutosaveInput
                  key={`${rowKey}-${key}-other`}
                  type="text"
                  value={school[otherKey] ?? null}
                  onCommit={v => handlers.onSaveSchoolField(school.id, otherKey, v)}
                  ariaLabel={`${label} - אחר, פירוט`}
                  className={`${ADMIN_INPUT_CLS} w-32 mt-1`}
                />
              )}
            </>
          );
        }
        if (key === "founded_year") return bc(
          <AdminAutosaveInput
            key={`${rowKey}-founded-year`}
            value={school.founded_year ?? null}
            // An unfinished / invalid year is never sent — only a full 4-digit year (or empty) —
            // and on blur the cell goes back to the saved year instead of showing unsaved text.
            parse={raw => (isValidFoundedYear(raw) ? foundedYearForApi(raw) : (school.founded_year ?? null))}
            format={v => (v ?? "")}
            onCommit={v => handlers.onSaveSchoolField(school.id, "founded_year", v)}
            ariaLabel="שנת ייסוד"
            title={FOUNDED_YEAR_ERROR}
            inputMode="numeric"
            className={`${ADMIN_INPUT_CLS} w-20`}
          />
        );
        if (key === "ministry_stage") return bc(
          <>
            <label htmlFor={`ministry-stage-${rowKey}`} className="sr-only">שלב חינוך</label>
            <select id={`ministry-stage-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-32`}
              value={school.ministry_stage || ""}
              onChange={e => handlers.onSaveSchoolField(school.id, "ministry_stage", e.target.value || null)}>
              <option value="">בחר</option>
              {MINISTRY_STAGE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            {school.ministry_stage === MINISTRY_STAGE_OTHER && (
              <AdminAutosaveInput
                key={`${rowKey}-ministry-stage-other`}
                type="text"
                value={school.ministry_stage_other_text ?? null}
                onCommit={v => handlers.onSaveSchoolField(school.id, "ministry_stage_other_text", v)}
                ariaLabel="שלב חינוך - אחר, פירוט"
                className={`${ADMIN_INPUT_CLS} w-32 mt-1`}
              />
            )}
          </>
        );
        if (key === "meetings_completed") return bc(school.meetings_stats ? String(school.meetings_stats.completed) : "—");
        if (key === "meetings_hours") return bc(school.meetings_stats ? formatAdminMeetingHours(school.meetings_stats.total_minutes) : "—");
        if (MEETING_TYPE_BREAKDOWN_COL_META[key]) {
          const bcMeta = MEETING_TYPE_BREAKDOWN_COL_META[key];
          const bucket = school.meetings_stats?.by_type?.[bcMeta.breakdownType];
          return bc(
            !bucket ? "—"
              : bcMeta.breakdownMetric === "completed" ? String(bucket.completed ?? 0)
              : formatAdminMeetingHours(bucket.total_minutes ?? 0)
          );
        }
        if (key === "service_type") return bc(
          <>
            <label htmlFor={`svc-${rowKey}`} className="sr-only">סוג שירות</label>
            <select id={`svc-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-28`}
              value={yad.service_type || ""}
              onChange={e => handlers.onSaveField(school.id, "service_type", e.target.value || null)}>
              <option value="">בחר</option>
              {SERVICE_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </>
        );
        if (key === "order_method") return bc(
          <>
            <MultiSelectChips key={rowKey} compact className="w-36" options={FUNDING_METHOD_OPTIONS}
              selected={yad.order_method || []}
              onChange={v => handlers.onSaveField(school.id, "order_method", v.length ? v : null)} />
            {(yad.order_method || []).includes("other") && (
              <AdminAutosaveInput
                key={`${rowKey}-other`}
                type="text"
                value={yad.order_method_other_text ?? null}
                onCommit={v => handlers.onSaveField(school.id, "order_method_other_text", v)}
                ariaLabel="אמצעי הזמנה - אחר, פירוט"
                className={`${ADMIN_INPUT_CLS} w-36 mt-1`}
              />
            )}
          </>
        );
        if (key === "order_amount_gefen") return bc(
          <AdminAutosaveInput
            key={rowKey}
            type="text"
            inputMode="numeric"
            value={yad.order_amount_gefen ?? null}
            format={formatAmount}
            parse={parseAmount}
            onCommit={v => handlers.onSaveField(school.id, "order_amount_gefen", v)}
            title={yad.order_amount_gefen_updated_by_name ? `${yad.order_amount_gefen_updated_by_name} - ${formatUpdatedAt(yad.order_amount_gefen_updated_at)}` : ""}
            ariaLabel='מחיר כולל מע"מ'
            className={`${ADMIN_INPUT_CLS} w-24`}
          />
        );
        if (NUMERIC_ADMIN_FIELDS.has(key)) return bc(
          <AdminAutosaveInput
            key={rowKey}
            type="number"
            value={yad[key] ?? null}
            parse={raw => (raw === "" ? null : Number(raw))}
            onCommit={v => handlers.onSaveField(school.id, key, v)}
            ariaLabel={colLabel}
            className={`${ADMIN_INPUT_CLS} no-spinner w-24`}
          />
        );
        if (key === "meeting_plan") {
          const summary = planSummary(yad.meeting_plan);
          return bc(
            <button type="button" onClick={() => handlers.onOpenMeetingPlan(school.id)}
              className="text-xs text-right max-w-[16rem] truncate px-2 py-1 rounded-md border border-transparent hover:border-slate-300 hover:bg-white"
              title={summary || undefined} aria-label={`עריכת תוכנית עבודה — ${school.name}`}>
              {summary || <span className="text-slate-400">— הגדרה</span>}
            </button>
          );
        }
        if (key === "meeting_duration_gefen" || key === "meeting_duration_current" || key === "meeting_duration_district") return bc(
          <HourMinuteInput idPrefix={`${key}-${rowKey}`} label={colLabel}
            inputClassName={`${ADMIN_INPUT_CLS} w-16 text-center`}
            minutes={yad[key] ?? null}
            onChange={v => handlers.onSaveField(school.id, key, v)} />
        );
        if (key === "advisor_gefen" || key === "advisor_current" || key === "advisor_district") {
          const serviceType = ADVISOR_FIELD_TO_SERVICE_TYPE[key];
          const listField = ADVISOR_FIELD_TO_LIST_FIELD[key];
          const list = school[listField] || [];
          return bc(
            <AdvisorSearch compact schoolId={school.id} selectedIds={list.map(a => a.id)} users={users}
              loadingUsers={loadingUsers}
              onChange={ids => handlers.onAdvisorSearchChange(school.id, serviceType, ids)}
              onRetry={handlers.onRetryLoadUsers}
              pending={list.length === 0 && (school.advisor_pending_types || []).includes(serviceType)}
              onPendingChange={on => handlers.onAdvisorPending(school.id, serviceType, on)} />
          );
        }
        if (key === "contract_sent" || key === "contract_received") return bc(
          <>
            <label htmlFor={`${key}-${rowKey}`} className="sr-only">{colLabel}</label>
            <select id={`${key}-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-20`}
              value={yad[key] === true ? "yes" : yad[key] === false ? "no" : ""}
              onChange={e => handlers.onSaveField(school.id, key, e.target.value === "yes" ? true : e.target.value === "no" ? false : null)}>
              <option value="">—</option>
              <option value="yes">כן</option>
              <option value="no">לא</option>
            </select>
          </>
        );
        if (key === "contract_file") return bc(
          yad.contract_file_name ? (
            <div className="flex items-center gap-2">
              <button type="button" onClick={() => handlers.onDownloadContractFile(school.id)} className="text-xs text-blue-600 hover:underline truncate max-w-[100px]">
                {yad.contract_file_name}
              </button>
              <button type="button" onClick={() => handlers.onOpenContractUpload(school.id)} className="text-xs text-slate-400 hover:text-slate-600">החלף</button>
            </div>
          ) : (
            <button type="button" onClick={() => handlers.onOpenContractUpload(school.id)} className="btn-ghost text-xs px-2 py-1">העלה קובץ</button>
          )
        );
        if (key === "closure_parents_status" || key === "closure_authority_status") {
          const val = yad[key];
          const colorCls = val === true ? "text-green-600" : val === false ? "text-red-600" : "text-slate-400";
          return bc(
            <>
              <label htmlFor={`${key}-${rowKey}`} className="sr-only">{colLabel}</label>
              <select id={`${key}-${rowKey}`} className={`${ADMIN_FIELD_CLS} w-24 font-semibold ${colorCls}`}
                value={val === true ? "yes" : val === false ? "no" : ""}
                onChange={e => handlers.onSaveField(school.id, key, e.target.value === "yes" ? true : e.target.value === "no" ? false : null)}>
                <option value="">—</option>
                <option value="yes">סגור</option>
                <option value="no">לא סגור</option>
              </select>
            </>
          );
        }
        if (key === "closure_parents_notes" || key === "closure_authority_notes") {
          // Read-only: a server-maintained summary of the signed notes in the school card's
          // "סגירת שנה" tab (newest note first, one line each) — notes are added there only.
          const text = yad[key] || "";
          const latest = text.split("\n")[0];
          return bc(
            <span title={text || undefined} className="text-right text-slate-600 truncate max-w-[160px] block">
              {latest ? (latest.length > 30 ? `${latest.slice(0, 30)}…` : latest) : "—"}
            </span>
          );
        }
        if (key === "quarterly_notes_1" || key === "quarterly_notes_2" || key === "quarterly_notes_3" || key === "quarterly_notes_4") {
          const q = key.slice(-1);
          const summary = quarterlyForSchool?.[q] || { count: 0, latest_segment: null };
          const notesKey = `${school.id}:${key}`;
          const isEditing = editingNotesKey === notesKey;

          if (summary.count >= 2) {
            return bc(
              <button type="button"
                onClick={() => handlers.onOpenNotesModal({ schoolId: school.id, quarter: Number(q) })}
                className="text-slate-400 hover:text-blue-600 transition-colors text-base leading-none" aria-label="פתח הערות">
                📝
              </button>
            );
          }

          const text = summary.latest_segment?.content || "";
          return bc(
            isEditing ? (
              <AdminNotesTextarea
                initialValue={text}
                ariaLabel={colLabel}
                className={`${ADMIN_FIELD_CLS} w-48 resize-y`}
                onCommit={(raw) => {
                  const v = raw.trim();
                  setEditingNotesKey(null);
                  if (v === text) return;
                  if (summary.count === 1) {
                    if (v) handlers.onSaveQuarterlyNoteEdit(school.id, summary.latest_segment.id, q, v);
                  } else if (v) {
                    handlers.onCreateQuarterlyNote(school.id, q, v);
                  }
                }}
              />
            ) : (
              <button type="button" onClick={() => setEditingNotesKey(notesKey)}
                className="text-right text-slate-600 hover:text-blue-600 truncate max-w-[160px] block">
                {text ? (text.length > 30 ? `${text.slice(0, 30)}…` : text) : "—"}
              </button>
            )
          );
        }
        if (key === "control_letter_received_date" || key === "control_letter_target_date") {
          const iso = controlLetterFieldValue(yad, key === "control_letter_target_date" ? "target_date" : "received_date");
          return bc(iso ? formatDDMMYY(iso) : "—");
        }
        if (key === "control_letter_days_to_answer") {
          const v = controlLetterFieldValue(yad, "days_to_answer");
          return bc(v ?? "—");
        }
        if (key === "control_letter_status") {
          const v = controlLetterFieldValue(yad, "status");
          const s = CONTROL_LETTER_STATUS_MAP[v || ""] || CONTROL_LETTER_STATUS_MAP[""];
          return bc(
            v ? (
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-2 py-0.5 rounded-full" style={{ background: s.bg, color: s.color }}>
                <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ background: s.dot }} aria-hidden="true" />
                {s.label}
              </span>
            ) : "—"
          );
        }
        if (key === "control_letter_notes") {
          const text = controlLetterFieldValue(yad, "notes") || "";
          return bc(
            <span title={text} className="truncate max-w-[160px] block">
              {text ? (text.length > 30 ? `${text.slice(0, 30)}…` : text) : "—"}
            </span>
          );
        }
        if (key === "control_letter_original_file" || key === "control_letter_response_file") {
          const kind = key === "control_letter_original_file" ? "original" : "response";
          const fileName = controlLetterFieldValue(yad, `${kind}_letter_file_name`);
          const primary = pickPrimaryControlLetter(yad?.control_letters);
          return bc(
            fileName && primary ? (
              <button
                type="button"
                onClick={() => handlers.onDownloadControlLetterFile(school.id, primary.division_type, kind, fileName)}
                className="text-xs text-blue-600 hover:underline truncate max-w-[100px]"
              >
                {fileName}
              </button>
            ) : "—"
          );
        }
        return bc("—");
      })}
    </tr>
  );
});

export default function AdminPage() {
  const location = useLocation();
  const navigate  = useNavigate();
  const [activeTab, setActiveTabState] = useState(() => new URLSearchParams(location.search).get("tab") || "schools");
  const setActiveTab = (id) => {
    setActiveTabState(id);
    navigate(`/admin?tab=${id}`, { replace: true });
  };
  const importRef = useRef(null);
  const userImportRef = useRef(null);
  const [myRole, setMyRole] = useState("");
  const [myUserId, setMyUserId] = useState(null);
  const [canDeleteSchool, setCanDeleteSchool] = useState(false);
  const [canInviteUsers, setCanInviteUsers] = useState(false);
  const [canDeleteUsers, setCanDeleteUsers] = useState(false);
  const [canManagePermissions, setCanManagePermissions] = useState(false);
  const [canManageManagerPermissions, setCanManageManagerPermissions] = useState(false);
  const [canDeleteMeetings, setCanDeleteMeetings] = useState(false);

  // Schools state
  const [schools, setSchools] = useState([]);
  const [addChooserOpen, setAddChooserOpen] = useState(false);
  // "+ הוסף בית ספר": directory / manual / Excel. Reopened when the add page's "חזרה" brings the user back.
  const [addMethodOpen, setAddMethodOpen] = useState(() => !!location.state?.openAddSchoolMethod);
  // The last import's file + mapping, so the problems window's "חזרה" reopens the mapping as it was.
  const [lastImportMapping, setLastImportMapping] = useState(null);
  useEffect(() => {
    // Consumed once — a refresh must not reopen the window.
    if (location.state?.openAddSchoolMethod) navigate(`${location.pathname}${location.search}`, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [loadingSchools, setLoadingSchools] = useState(true);
  const [schoolForm, setSchoolForm] = useState(EMPTY_FORM);
  // "חשבונות במערכת גפן" in the add/edit school modal — saved with PUT /schools/{id}/accounts,
  // which also re-derives schools.stage (shown live via effectiveSchoolFormStage).
  const [accountsDraft, setAccountsDraft] = useState([]);
  const [originalAccountsDraft, setOriginalAccountsDraft] = useState([]);
  // Accounts are per academic year; this modal edits the current year's list — the same year
  // its "פרטי ליווי" fields save to.
  const [accountsRemovalPrompt, setAccountsRemovalPrompt] = useState(null); // {removed}
  // "פגישה אחת או נפרדות?" — asked once per coordinator choice (separateAskedForRef) on save.
  const [separatePrompt, setSeparatePrompt] = useState(false);
  const separateAskedForRef = useRef(null);
  // One phone number on several contacts — asked once per set of repeats ("שמור בכל זאת").
  const [phoneDupPrompt, setPhoneDupPrompt] = useState(null);
  const phoneDupConfirmedRef = useRef(null);
  const [accessLinkedToAdvisors, setAccessLinkedToAdvisors] = useState(false);
  const [editingSchool, setEditingSchool] = useState(null);
  const [showSchoolForm, setShowSchoolForm] = useState(false);
  useEffect(() => { if (!showSchoolForm) { separateAskedForRef.current = null; phoneDupConfirmedRef.current = null; } }, [showSchoolForm]);
  const [savingSchool, setSavingSchool] = useState(false);
  const [triedSave, setTriedSave] = useState(false);
  const [schoolConflict, setSchoolConflict] = useState(null); // {existing_school_id, existing_school_name, existing_school_status} from a 409
  const [importResult, setImportResult] = useState(null);
  const [importing, setImporting] = useState(false);
  const [importMappingData, setImportMappingData] = useState(null);
  const [importProgressMsg, setImportProgressMsg] = useState("");
  // Pending interactive-resolution state for the school import: { rows: [planRow, ...] }.
  // When set, <SchoolImportProblemsModal> is shown and blocks the commit until every
  // row is either fully resolved or excluded.
  const [importPlan, setImportPlan] = useState(null);
  // Admin schools table state (ניהול → בתי ספר: מחירים/חוזים/תשלומים, per school year)
  const [adminAcademicYear, setAdminAcademicYear] = useState(DEFAULT_ACADEMIC_YEAR);
  const [yearAdminData, setYearAdminData] = useState({}); // school_id -> row
  const [loadingYearAdminData, setLoadingYearAdminData] = useState(false);
  const [adminColOrder, setAdminColOrder] = useState(ADMIN_DEFAULT_COL_ORDER);
  const [adminColVisible, setAdminColVisible] = useState(ADMIN_DEFAULT_COL_VISIBLE);
  const [showAdminColPicker, setShowAdminColPicker] = useState(false);
  const [adminSortSpecs, setAdminSortSpecs] = useState([]); // [{key, dir}] — [0] = primary (ColumnHeaderFilter)
  const [adminSearchQuery, setAdminSearchQuery] = useState("");
  const [adminColumnFilters, setAdminColumnFilters] = useState({}); // {[colKey]: ColumnHeaderFilter spec}
  const [openAdminFilterKey, setOpenAdminFilterKey] = useState(null); // only one column's filter menu open at a time
  // Debounced copy of the search box — the filter/sort pipeline over the full schools list
  // recomputes off this, not off every keystroke.
  const debouncedAdminSearch = useDebouncedValue(adminSearchQuery, 250);
  const [uploadingContractFor, setUploadingContractFor] = useState(null);
  const [editingAdminNotesKey, setEditingAdminNotesKey] = useState(null); // `${schoolId}:${field}` of the notes cell currently in edit mode
  const [quarterlyNotesSummary, setQuarterlyNotesSummary] = useState({}); // school_id -> {"1":{count,latest_segment}, "2":..., "3":..., "4":...}
  const [showSchoolNotesModalFor, setShowSchoolNotesModalFor] = useState(null); // {schoolId, quarter} | null — focused-quarter notes modal
  // Excel-style bulk column edit (ניהול → בתי ספר): select several cells in ONE column, edit
  // one of them, confirm, and the value (or — for advisor columns — an additive assignment)
  // applies to the rest. bulkSelection.field gates which column is currently selectable;
  // picking a cell in a different column replaces the whole selection.
  const [bulkEditMode, setBulkEditMode] = useState(false);
  const [bulkSelection, setBulkSelection] = useState({ field: null, schoolIds: new Set() });
  const [bulkConfirm, setBulkConfirm] = useState(null); // pending "apply to N more schools?" confirmation
  const [bulkApplying, setBulkApplying] = useState(false);
  // Single-slot undo buffer (not a stack) — only the most recent bulk action is undoable.
  // kind: "overwrite" (year-admin-data or schools field) | "advisor_add" (additive typed-advisor assignment).
  const [bulkUndo, setBulkUndo] = useState(null);
  // "תוכנית עבודה" grid editor: {schoolIds, bulk} — bulk when opened on a cell that is part of a
  // multi-cell selection of that column.
  const [meetingPlanEdit, setMeetingPlanEdit] = useState(null);
  const [meetingPlanSaving, setMeetingPlanSaving] = useState(false);
  const [meetingPlanError, setMeetingPlanError] = useState("");
  // Shown when a grid edit is refused because an active client would be left without a
  // required accompanying advisor (see missingActiveAdvisorTypes).
  const [advisorGapNotice, setAdvisorGapNotice] = useState("");
  const [myFullName, setMyFullName] = useState("");
  const adminContractInputRef = useRef(null);
  const adminColPickerRef = useRef(null);
  const adminColPickerMenuRef = useRef(null);
  const adminColToolbarRef = useRef(null);
  const [adminColPickerQuery, setAdminColPickerQuery] = useState("");
  const [adminColPickerPos, setAdminColPickerPos] = useState(null); // { top, right } in viewport coords

  // Accounts state
  const [schoolAccounts, setSchoolAccounts] = useState({});

  // Advisors per school (school form)
  const [schoolAdvisors, setSchoolAdvisors] = useState({});

  // Per-service-type "יועץ מלווה [גפן/שוטף/מחוז]" draft selection for the school form
  // (add + edit) — same pattern as SchoolPage.jsx/AddSchoolPage.jsx: diffed against
  // originalTypedAdvisorIds and only the net add/remove calls sent on save.
  const EMPTY_TYPED_ADVISOR_IDS = { gefen: [], current: [], district: [] };
  const [draftTypedAdvisorIds, setDraftTypedAdvisorIds] = useState(EMPTY_TYPED_ADVISOR_IDS);
  const [originalTypedAdvisorIds, setOriginalTypedAdvisorIds] = useState(EMPTY_TYPED_ADVISOR_IDS);

  // "פרטי ליווי" draft form for the school form (add + edit) — school_year_admin_data fields,
  // same shape as AddSchoolPage.jsx's yearAdminForm. Loaded from the server when editing an
  // existing school, sent as one PUT .../year-admin-data on save (not per-field, unlike
  // SchoolPage.jsx's own ליווי tab which saves each field immediately on change).
  const EMPTY_YEAR_ADMIN_FORM = {
    client_status: null, service_type: null, order_method: [], order_method_other_text: null, order_amount_gefen: null,
    meeting_allocation_gefen: null, meeting_allocation_current: null, meeting_allocation_district: null,
    meeting_duration_gefen: null, meeting_duration_current: null, meeting_duration_district: null,
    meeting_plan: null,
  };
  const [yearAdminForm, setYearAdminForm] = useState(EMPTY_YEAR_ADMIN_FORM);
  // "תוכנית עבודה" editor open in the school form for this service type, or null.
  const [formPlanType, setFormPlanType] = useState(null);
  // Edit mode only: the ליווי values exactly as loaded from the server, so save sends ONLY
  // the fields the user actually changed (never the whole form). Sending the whole form used
  // to wipe real data: if save happened before the async GET returned, or the GET failed
  // (form = EMPTY), or the previous school's form was still showing, nulls/another school's
  // values were written over this school's row.
  const [yearAdminOriginal, setYearAdminOriginal] = useState(null);
  // "idle" (new school — full form is sent) | "loading" | "loaded" | "failed"
  const [yearAdminLoadState, setYearAdminLoadState] = useState("idle");
  // Bumped on load — part of the `key` of the uncontrolled (defaultValue) ליווי inputs so they
  // remount with the loaded value instead of keeping the empty default (and blurring it back).
  const [yearAdminLoadVersion, setYearAdminLoadVersion] = useState(0);
  // Which school the in-flight ליווי GET is for — a late response for a school that is no
  // longer open is dropped instead of filling (and later being saved into) another school.
  const yearAdminLoadForRef = useRef(null);
  const yearAdminLocked = yearAdminLoadState === "loading" || yearAdminLoadState === "failed";

  function resetYearAdminForm() {
    yearAdminLoadForRef.current = null;
    setYearAdminForm(EMPTY_YEAR_ADMIN_FORM);
    setYearAdminOriginal(null);
    setYearAdminLoadState("idle");
  }

  // Only the fields changed relative to what was loaded. null/""/[] are treated as equal
  // (all mean "empty") so merely touching a field doesn't produce a spurious write.
  function yearAdminFormDiff(form, original) {
    const norm = v => (v === "" || (Array.isArray(v) && v.length === 0) ? null : v ?? null);
    const diff = {};
    for (const f of Object.keys(EMPTY_YEAR_ADMIN_FORM)) {
      if (JSON.stringify(norm(form[f])) !== JSON.stringify(norm(original?.[f]))) diff[f] = form[f];
    }
    return diff;
  }

  // Delete confirmation modal
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [deletingSchool, setDeletingSchool] = useState(false);
  const [showSchoolFormDots, setShowSchoolFormDots] = useState(false);
  const [removedInfo, setRemovedInfo] = useState(null);
  const [restoreSuccessSchoolName, setRestoreSuccessSchoolName] = useState(null);
  // The recycle bin is collapsed by default — rarely used.
  const [recycleBinOpen, setRecycleBinOpen] = useState(false);
  const schoolFormDotsRef = useRef(null);

  // Users state
  const [users, setUsers] = useState([]);
  const [loadingUsers, setLoadingUsers] = useState(false);
  const [overrideCounts, setOverrideCounts] = useState({});  // { [userId]: count }
  const [voicenterEnabled, setVoicenterEnabled] = useState(false);
  const [voicenterKnownReps, setVoicenterKnownReps] = useState([]); // [{ representative_code, representative_name }]
  const [voicenterMappings, setVoicenterMappings] = useState([]); // [{ id, representative_code, representative_name, advisor_id }]
  const [openActionsMenu, setOpenActionsMenu] = useState(null); // userId of open 3-dot menu
  const [roleError, setRoleError] = useState("");
  const [roleChangeConfirm, setRoleChangeConfirm] = useState(null); // { userId, userName, oldRole, newRole }
  const [inviteForm, setInviteForm] = useState({ email: "", full_name: "", role: "advisor", control_domains: [], control_domain_levels: {}, work_phone: "" });
  const [inviting, setInviting] = useState(false);
  const [inviteMsg, setInviteMsg] = useState("");
  const [showAddUserModal, setShowAddUserModal] = useState(false);
  const [phoneDrafts, setPhoneDrafts] = useState({});
  const [phoneErrors, setPhoneErrors] = useState({});
  const [phoneEditingIds, setPhoneEditingIds] = useState(() => new Set());
  const [birthEditingIds, setBirthEditingIds] = useState(() => new Set());
  // Users table: per-column sort + type-aware filter + "עמודות להצגה" (localStorage only).
  const [userColFilters, setUserColFilters] = useState({}); // { [colKey]: FilterSpec }
  const [userSortSpec, setUserSortSpec] = useState(null);   // null | { key, dir }
  const [userColVisible, setUserColVisible] = useState(
    () => loadColVisible(buildUserColumns(), USERS_COL_LS_KEY),
  );
  const WORK_PHONE_REGEX = /^05\d{8}$/;
  function formatWorkPhone(phone) {
    if (!phone) return "";
    return `${phone.slice(0, 3)}-${phone.slice(3)}`;
  }
  const [userImportMappingData, setUserImportMappingData] = useState(null);
  const [importingUsers, setImportingUsers] = useState(false);
  const [userImportResult, setUserImportResult] = useState(null);
  const [userImportProgressMsg, setUserImportProgressMsg] = useState("");
  const [resendingUserId, setResendingUserId] = useState(null);
  const [resendMsg, setResendMsg] = useState(null); // { id, ok }
  const [resettingMfaUserId, setResettingMfaUserId] = useState(null);

  // User edit / delete
  const [editingUser, setEditingUser] = useState(null);
  const [editingUserName, setEditingUserName] = useState("");
  const [savingUser, setSavingUser] = useState(false);
  const [userToDelete, setUserToDelete] = useState(null);
  const [userMeetingsConflict, setUserMeetingsConflict] = useState(null);
  const [userSchoolsConflict, setUserSchoolsConflict] = useState(null);
  const [confirmingUserDelete, setConfirmingUserDelete] = useState(false);
  const [userDeleteError, setUserDeleteError] = useState("");

  // Union of the 3 typed advisor lists — source for "גישה" when linked to "היועצים המלווים",
  // same pattern as AddSchoolPage.jsx's draftLinkedAdvisorIds.
  const draftLinkedAdvisorIds = [...new Set([
    ...draftTypedAdvisorIds.gefen, ...draftTypedAdvisorIds.current, ...draftTypedAdvisorIds.district,
  ])];

  const schoolFormDirty = showSchoolForm && (
    editingSchool !== null ||
    !!(schoolForm.name || schoolForm.symbol || accountsDraft.length > 0 || draftLinkedAdvisorIds.length > 0)
  );

  // Only the current year's accounts drive the six-year contact rows (schools.stage mirror).
  const effectiveSchoolFormStage = deriveStage(accountsDraft);
  const adminMeetingsRef = useRef(null);
  const [meetingsGuardActive, setMeetingsGuardActive] = useState(false);
  const [meetingGuardBusy, setMeetingGuardBusy] = useState(false);

  const isDirty = schoolFormDirty || editingUser !== null || !!(inviteForm.email || inviteForm.full_name) || meetingsGuardActive;
  // "הגדרות" / a meetings round being prepared with unsaved changes: the same question when leaving
  // the page or the tab.
  const settingsGuardRef = useRef(null);
  const [pendingTab, setPendingTab] = useState(null);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const blocker = useBlocker(() => isDirty || !!settingsGuardRef.current?.hasUnsaved());
  function changeTab(id) {
    if (id !== activeTab && settingsGuardRef.current?.hasUnsaved()) { setPendingTab(id); return; }
    setActiveTab(id);
  }
  const blockSaving = savingSchool || savingUser || inviting;

  async function handleSaveAndProceed() {
    if (settingsGuardRef.current?.hasUnsaved()) {
      setSettingsSaving(true);
      const ok = await settingsGuardRef.current.save();
      setSettingsSaving(false);
      if (!ok) { blocker.reset?.(); return; }
      if (!isDirty) { blocker.proceed?.(); return; }
    }
    if (showSchoolForm) {
      const saved = await saveSchool();
      if (saved) blocker.proceed?.();
      else blocker.reset?.();
      return;
    }
    if (editingUser !== null) {
      await saveEditUser();
      blocker.proceed?.();
      return;
    }
    if (inviteForm.email && inviteForm.full_name) {
      await inviteUser();
    }
    setInviteForm({ email: "", full_name: "", role: "advisor", control_domains: [], control_domain_levels: {}, work_phone: "" });
    blocker.proceed?.();
  }

  function handleDiscardAndProceed() {
    settingsGuardRef.current?.discard();
    setShowSchoolForm(false);
    setEditingSchool(null);
    setSchoolForm(EMPTY_FORM);
    setDraftTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
    setOriginalTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
    resetYearAdminForm();
    setAccountsDraft([]);
    setOriginalAccountsDraft([]);
    setTriedSave(false);
    setAccessLinkedToAdvisors(false);
    setEditingUser(null);
    setEditingUserName("");
    setInviteForm({ email: "", full_name: "", role: "advisor", control_domains: [], control_domain_levels: {}, work_phone: "" });
    setInviteMsg("");
    blocker.proceed?.();
  }

  // Permissions state
  const [permDefaults, setPermDefaults] = useState(null);   // { [key]: { label, manager, advisor } }
  // Effective (incl. personal override) — from /schools/users/me
  const [canViewOrgSettings, setCanViewOrgSettings] = useState(false);
  const [permLoading, setPermLoading] = useState(false);
  const [permSaving, setPermSaving] = useState({});          // { [roleKey]: true }
  const [permError, setPermError] = useState("");
  // Per-user overrides panel
  const [overrideUser, setOverrideUser] = useState(null);    // user object
  const [overrides, setOverrides] = useState({});            // { [perm]: true|false }
  const [overrideLoading, setOverrideLoading] = useState(false);
  const [overrideSaving, setOverrideSaving] = useState({});  // { [perm]: true }

  // Billing tab
  const [billingMonthTab, setBillingMonthTab] = useState(null);
  const [billingData] = useState({});                        // { "YYYY-MM": { ... } } — populated when billing DB is connected

  async function loadPermDefaults() {
    setPermLoading(true);
    setPermError("");
    try {
      const res = await axios.get("/schools/permissions/defaults");
      setPermDefaults(res.data);
    } catch {
      setPermError("שגיאה בטעינת ההרשאות — נסה לרענן");
    } finally {
      setPermLoading(false);
    }
  }

  async function savePermDefault(role, permission, allowed) {
    const key = `${role}_${permission}`;
    setPermSaving(s => ({ ...s, [key]: true }));
    // enabling can_manage_billing must also enable can_view_billing
    // enabling can_edit_org_settings must also enable can_view_org_settings
    const alsoEnable = (permission === "can_manage_billing" && allowed) ? "can_view_billing"
      : (permission === "can_edit_org_settings" && allowed) ? "can_view_org_settings" : null;
    // disabling can_edit_school_directly must also disable can_delete_schools
    // disabling can_view_org_settings must also disable can_edit_org_settings
    const alsoDisable = (permission === "can_edit_school_directly" && !allowed) ? "can_delete_schools"
      : (permission === "can_view_org_settings" && !allowed) ? "can_edit_org_settings" : null;
    // enabling can_edit_school_directly must also enable can_request_school_update (it becomes irrelevant but keep value consistent)
    // no cascade needed — the toggle just grays out; value stays for when direct edit is turned off again
    try {
      await axios.put("/schools/permissions/defaults", { role, permission, allowed });
      setPermDefaults(d => ({ ...d, [permission]: { ...d[permission], [role]: allowed } }));
      if (alsoEnable && permDefaults?.[alsoEnable]?.[role] === false) {
        await axios.put("/schools/permissions/defaults", { role, permission: alsoEnable, allowed: true });
        setPermDefaults(d => ({ ...d, [alsoEnable]: { ...d[alsoEnable], [role]: true } }));
      }
      if (alsoDisable && permDefaults?.[alsoDisable]?.[role] === true) {
        await axios.put("/schools/permissions/defaults", { role, permission: alsoDisable, allowed: false });
        setPermDefaults(d => ({ ...d, [alsoDisable]: { ...d[alsoDisable], [role]: false } }));
      }
    } catch {
      setPermError("שגיאה בשמירה — נסה שוב");
    } finally {
      setPermSaving(s => { const n = { ...s }; delete n[key]; return n; });
    }
  }

  async function openOverridePanel(u) {
    setOverrideUser(u);
    setOverrides({});
    setOverrideLoading(true);
    try {
      const res = await axios.get(`/schools/permissions/overrides/${u.id}`);
      setOverrides(res.data || {});
    } catch {
      /* non-fatal */
    } finally {
      setOverrideLoading(false);
    }
  }

  async function saveOverride(permission, allowed) {
    setOverrideSaving(s => ({ ...s, [permission]: true }));
    try {
      await axios.put(`/schools/permissions/overrides/${overrideUser.id}`, { permission, allowed });
      const userId = overrideUser.id;
      setOverrides(o => {
        const n = { ...o };
        if (allowed === null) delete n[permission];
        else n[permission] = allowed;
        setOverrideCounts(c => ({ ...c, [userId]: Object.keys(n).length }));
        return n;
      });
    } catch {
      /* non-fatal */
    } finally {
      setOverrideSaving(s => { const n = { ...s }; delete n[permission]; return n; });
    }
  }


  useEffect(() => {
    loadSchools();
    supabase.auth.getSession().then(({ data }) => {
      const role = data.session?.user?.user_metadata?.role || "";
      setMyRole(role);
      setMyUserId(data.session?.user?.id || null);
      // eagerly load permissions so billing tab visibility is known immediately
      if (!permDefaults && !permLoading) loadPermDefaults();
      // Confirm role from server — JWT user_metadata can be stale after role changes
      axios.get("/schools/users/me").then(res => {
        if (res.data?.role) setMyRole(res.data.role);
        setMyFullName(res.data?.full_name || "");
        setCanDeleteSchool(!!res.data?.can_delete_schools);
        setCanInviteUsers(!!res.data?.can_invite_users);
        setCanDeleteUsers(!!res.data?.can_delete_users);
        setCanManagePermissions(!!res.data?.can_manage_user_permissions);
        setCanManageManagerPermissions(!!res.data?.can_manage_manager_permissions);
        setCanDeleteMeetings(!!res.data?.can_delete_own_meetings);
        setCanViewOrgSettings(!!res.data?.can_view_org_settings);
      }).catch(() => {});
    });
  }, []);
  // "schools" added so the inline <AdvisorSearch> advisor-assignment editors in the admin
  // schools table (ניהול → בתי ספר) have a user list to pick from, lazily, the same way the
  // other tabs that embed AdvisorSearch/this picker already do.
  useEffect(() => { if ((activeTab === "schools" || activeTab === "users" || activeTab === "billing" || activeTab === "connections") && users.length === 0) loadUsers(); }, [activeTab]);
  useEffect(() => { if (activeTab === "users" && users.length > 0) refreshCallsMappingData(); }, [activeTab]);
  useEffect(() => { if (activeTab === "permissions" && !permDefaults && !permLoading) loadPermDefaults(); }, [activeTab]);
  // Advisors must not access the admin area — redirect immediately once role is confirmed
  useEffect(() => { if (myRole === "advisor") navigate("/", { replace: true }); }, [myRole]);

  async function loadYearAdminData(year) {
    setLoadingYearAdminData(true);
    try {
      const res = await axios.get("/schools/year-admin-data", { params: { academic_year: year } });
      setYearAdminData(res.data && typeof res.data === "object" ? res.data : {});
    } catch {
      setYearAdminData({});
    } finally {
      setLoadingYearAdminData(false);
    }
  }
  useEffect(() => {
    if (myRole === "owner" || myRole === "manager") loadYearAdminData(adminAcademicYear);
  }, [adminAcademicYear, myRole]);

  // Quarterly notes have no academic-year dimension (perpetual per-school bucket), so this
  // only needs to (re)load when the schools list itself changes, not per selected year.
  useEffect(() => {
    if ((myRole === "owner" || myRole === "manager") && schools.length > 0) {
      loadQuarterlyNotesSummary(schools.map(s => s.id));
    }
  }, [schools, myRole]);

  // Restore admin-table column prefs (mirrors DashboardPage's col_order/col_visible pattern,
  // stored under separate keys/columns so the two tables' layouts don't collide).
  useEffect(() => {
    if (!myUserId) return;
    try {
      const savedOrder = JSON.parse(localStorage.getItem(`admin-schools-col-order-${myUserId}`) || "null");
      if (Array.isArray(savedOrder) && savedOrder.length > 0 && savedOrder.every(isKnownAdminColumnKey)) setAdminColOrder(savedOrder);
      const savedVisible = JSON.parse(localStorage.getItem(`admin-schools-col-visible-${myUserId}`) || "null");
      if (savedVisible && typeof savedVisible === "object" && Object.keys(savedVisible).every(isKnownAdminColumnKey)) setAdminColVisible(savedVisible);
    } catch {}
    supabase.from("profiles").select("admin_col_order, admin_col_visible").eq("id", myUserId).single().then(({ data }) => {
      if (data?.admin_col_order && Array.isArray(data.admin_col_order) && data.admin_col_order.length > 0 && data.admin_col_order.every(isKnownAdminColumnKey)) {
        setAdminColOrder(data.admin_col_order);
      }
      if (data?.admin_col_visible && typeof data.admin_col_visible === "object" && Object.keys(data.admin_col_visible).every(isKnownAdminColumnKey)) {
        setAdminColVisible(data.admin_col_visible);
      }
    }).catch(() => {});
  }, [myUserId]);

  // A user with previously-saved admin_col_order/admin_col_visible (from before the closure
  // columns existed) has a restored adminColOrder that doesn't contain those keys — toggling
  // their visibility checkbox would flip adminColVisible but the column still wouldn't render,
  // since the render list is `adminColOrder.filter(k => adminColVisible[k] && ...)`. Back-fill
  // any missing ADMIN_ALL_COLUMNS keys in (hidden by default) once restoration settles. The
  // missing-check guard makes this converge after one extra render instead of looping.
  useEffect(() => {
    const missingOrder = ADMIN_DEFAULT_COL_ORDER.filter(k => !adminColOrder.includes(k));
    const missingVisible = ADMIN_ALL_COLUMNS.filter(c => !(c.key in adminColVisible));
    if (missingOrder.length === 0 && missingVisible.length === 0) return;
    const nextOrder = missingOrder.length ? [...adminColOrder, ...missingOrder] : adminColOrder;
    const nextVisible = missingVisible.length
      ? { ...adminColVisible, ...Object.fromEntries(missingVisible.map(c => [c.key, false])) }
      : adminColVisible;
    setAdminColOrder(nextOrder);
    setAdminColVisible(nextVisible);
    saveAdminColPrefs(nextOrder, nextVisible);
  }, [adminColOrder, adminColVisible]);

  // Same panel as DashboardPage's "עמודות להצגה": portaled (fixed) so the table never clips it,
  // right edge aligned with the right edge of the tab's button row (the button sits in it).
  // Follows the button when the page scrolls or the window resizes (a fixed panel would
  // otherwise stay behind, detached from it).
  useEffect(() => {
    if (!showAdminColPicker) return;
    function place() {
      const buttonRect = adminColPickerRef.current?.getBoundingClientRect();
      if (!buttonRect) return;
      const toolbarRight = adminColToolbarRef.current?.getBoundingClientRect().right ?? buttonRect.right;
      const top = buttonRect.bottom + 6;
      const right = window.innerWidth - toolbarRight;
      // Same position → same object, so scrolling the table doesn't re-render the whole page.
      setAdminColPickerPos(prev => (prev && prev.top === top && prev.right === right ? prev : { top, right }));
    }
    place();
    function handleScroll(e) {
      if (adminColPickerMenuRef.current?.contains(e.target)) return; // the panel's own list
      place();
    }
    window.addEventListener("resize", place);
    window.addEventListener("scroll", handleScroll, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", handleScroll, true);
    };
  }, [showAdminColPicker]);

  useEffect(() => {
    if (!showAdminColPicker) return;
    function handleOutside(e) {
      const insideButton = adminColPickerRef.current?.contains(e.target);
      const insideMenu = adminColPickerMenuRef.current?.contains(e.target);
      if (!insideButton && !insideMenu) setShowAdminColPicker(false);
    }
    function handleKey(e) {
      if (e.key !== "Escape") return;
      setShowAdminColPicker(false);
      adminColPickerRef.current?.querySelector("button")?.focus();
    }
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleKey);
    };
  }, [showAdminColPicker]);

  // Restore admin-table column filters (localStorage only — per-device, mirrors col-order/visible pattern).
  useEffect(() => {
    if (!myUserId) return;
    try {
      const saved = JSON.parse(localStorage.getItem(`admin-schools-col-filters-${myUserId}`) || "null");
      setAdminColumnFilters(validAdminFilters(saved));
    } catch {}
  }, [myUserId]);

  useEffect(() => {
    if (!myUserId) return;
    localStorage.setItem(`admin-schools-col-filters-${myUserId}`, JSON.stringify(adminColumnFilters));
  }, [adminColumnFilters, myUserId]);

  function saveAdminColPrefs(order, visible) {
    if (!myUserId) return;
    localStorage.setItem(`admin-schools-col-order-${myUserId}`, JSON.stringify(order));
    localStorage.setItem(`admin-schools-col-visible-${myUserId}`, JSON.stringify(visible));
    supabase.from("profiles").update({ admin_col_order: order, admin_col_visible: visible }).eq("id", myUserId).then(() => {});
  }

  function toggleAdminColVisible(key) {
    setAdminColVisible(prev => {
      const next = { ...prev, [key]: !prev[key] };
      saveAdminColPrefs(adminColOrder, next);
      return next;
    });
  }

  // Per-(school, field) save counter + in-flight count: only the newest save of a field may
  // write its server value back, and no response may overwrite another field of the same
  // school whose own save is still in flight. The response is MERGED into the row (never
  // replaces it), so fields it doesn't carry aren't dropped.
  const yearAdminSaveSeqRef = useRef({});
  const yearAdminSaveInflightRef = useRef({});

  async function saveYearAdminField(schoolId, field, value) {
    const year = adminAcademicYear;
    const k = `${schoolId}:${field}`;
    const seq = (yearAdminSaveSeqRef.current[k] || 0) + 1;
    yearAdminSaveSeqRef.current[k] = seq;
    yearAdminSaveInflightRef.current[k] = (yearAdminSaveInflightRef.current[k] || 0) + 1;
    setYearAdminData(prev => ({
      ...prev,
      [schoolId]: { ...(prev[schoolId] || {}), school_id: schoolId, [field]: value },
    }));
    try {
      const res = await axios.put(`/schools/${schoolId}/year-admin-data`, { [field]: value }, { params: { academic_year: year }, ...surface("admin_grid") });
      const data = res.data && typeof res.data === "object" ? res.data : {};
      const inflight = yearAdminSaveInflightRef.current;
      const skip = new Set(
        Object.keys(inflight)
          .filter(key => inflight[key] > 0 && key !== k && key.startsWith(`${schoolId}:`))
          .map(key => key.slice(schoolId.length + 1)),
      );
      if (yearAdminSaveSeqRef.current[k] !== seq) skip.add(field);
      setYearAdminData(prev => {
        const row = { ...(prev[schoolId] || {}), school_id: schoolId };
        for (const [f, v] of Object.entries(data)) if (!skip.has(f)) row[f] = v;
        return { ...prev, [schoolId]: row };
      });
    } catch {
      loadYearAdminData(year);
    } finally {
      yearAdminSaveInflightRef.current[k] = Math.max(0, (yearAdminSaveInflightRef.current[k] || 1) - 1);
    }
  }

  // Single-cell save for `schools`-table fields exposed in the admin table (finance_software
  // + its "other" free text) — same optimistic/revert-on-error shape as saveYearAdminField.
  // Goes through PUT /schools/bulk-field with one item: PUT /schools/{id} requires the full
  // SchoolIn body (`name` is mandatory) and drops null values, so it can't do a one-field save.
  async function saveSchoolField(schoolId, field, value) {
    setSchools(prev => prev.map(s => (s.id === schoolId ? { ...s, [field]: value } : s)));
    try {
      const res = await axios.put("/schools/bulk-field", { field, items: [{ school_id: schoolId, value }] }, surface("admin_grid"));
      const saved = res.data.updated?.[0]?.data;
      if (!saved) { loadSchools(); return; }
      setSchools(prev => prev.map(s => (s.id === schoolId ? { ...s, ...saved } : s)));
    } catch {
      loadSchools();
    }
  }

  // Single-cell advisor assignment diff+save for the admin table's inline <AdvisorSearch> —
  // mirrors the add/remove diff SchoolPage.jsx sends on its own "ליווי" save.
  async function saveTypedAdvisorIds(schoolId, serviceType, newIds) {
    const listField = ADVISOR_FIELD_TO_LIST_FIELD[`advisor_${serviceType}`];
    const school = schools.find(s => s.id === schoolId);
    const oldIds = (school?.[listField] || []).map(a => a.id);
    const added = newIds.filter(id => !oldIds.includes(id));
    const removed = oldIds.filter(id => !newIds.includes(id));
    if (added.length === 0 && removed.length === 0) return;
    // An assigned advisor drops the type's "טרם הוגדר" mark on the server (advisor_pending.clear_pending)
    // — drop it here too, or removing that advisor later would pass the "active needs an advisor" guard.
    setSchools(prev => prev.map(s => (s.id === schoolId
      ? {
          ...s, [listField]: newIds.map(id => users.find(u => u.id === id)).filter(Boolean),
          ...(added.length ? { advisor_pending_types: (s.advisor_pending_types || []).filter(t => t !== serviceType) } : {}),
        }
      : s)));
    try {
      await Promise.all([
        ...added.map(id => axios.post(`/schools/${schoolId}/advisors/${serviceType}`, { advisor_id: id }, surface("admin_grid"))),
        ...removed.map(id => axios.delete(`/schools/${schoolId}/advisors/${serviceType}/${id}`, surface("admin_grid"))),
      ]);
    } catch {
      loadSchools();
    }
  }

  // --- Bulk column edit (ניהול → בתי ספר) -----------------------------------------------
  // Selection clears whenever bulk-edit mode is turned off, the academic year changes, or the
  // user leaves the schools tab — a stale selection/undo referencing a different year or an
  // unmounted table would be confusing, not useful.
  useEffect(() => {
    if (!bulkEditMode) {
      setBulkSelection({ field: null, schoolIds: new Set() });
      setBulkConfirm(null);
      setBulkUndo(null);
    }
  }, [bulkEditMode]);
  useEffect(() => {
    setBulkSelection({ field: null, schoolIds: new Set() });
    setBulkConfirm(null);
    setBulkUndo(null);
  }, [adminAcademicYear]);
  useEffect(() => {
    if (activeTab !== "schools") {
      setBulkSelection({ field: null, schoolIds: new Set() });
      setBulkConfirm(null);
      setBulkUndo(null);
    }
  }, [activeTab]);

  function toggleBulkCell(field, schoolId) {
    if (bulkSelection.field && bulkSelection.field !== field) {
      setBulkSelection({ field, schoolIds: new Set([schoolId]) });
      return;
    }
    setBulkSelection(prev => {
      const next = new Set(prev.schoolIds);
      if (next.has(schoolId)) next.delete(schoolId); else next.add(schoolId);
      return { field, schoolIds: next };
    });
  }

  function selectAllInBulkColumn(field, schoolIds) {
    setBulkSelection({ field, schoolIds: new Set(schoolIds) });
  }

  function clearBulkSelection() {
    setBulkSelection({ field: null, schoolIds: new Set() });
  }

  // Wraps the existing single-cell saves: the cell's own autosave always fires normally and
  // immediately; if bulk-edit mode is on and other cells are selected in this same column, a
  // short confirmation is offered before propagating the same value to them too.
  // Same rule as the edit modal's save (saveSchool): an "active" client must have an
  // accompanying advisor for every type its service type requires. `overrides` = the
  // year-admin values about to be saved; `advisorOverrides` = {type: ids} about to be saved.
  function missingActiveAdvisorTypes(schoolId, overrides = {}, advisorOverrides = {}) {
    const yad = { ...(yearAdminData[schoolId] || {}), ...overrides };
    if (yad.client_status !== "active") return [];
    const school = schools.find(s => s.id === schoolId);
    // A type marked "טרם הוגדר" (schools.advisor_pending_types) is allowed to stay empty.
    return activeServiceTypes(yad.service_type).filter(t =>
      (advisorOverrides[t] ?? (school?.[`advisors_${t}`] || [])).length === 0
      && !(school?.advisor_pending_types || []).includes(t));
  }

  function advisorGapMessage(schoolId, types, field) {
    const name = schools.find(s => s.id === schoolId)?.name || "בית הספר";
    const labels = types.map(t => `[${SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t}]`).join(", ");
    const action = field === "advisor" ? "להסיר את היועץ המלווה האחרון"
      : field === "service_type" ? "לשנות את סוג השירות" : 'לסמן "פעיל"';
    return `לא ניתן ${action} של ${name}: לקוח פעיל חייב יועץ מלווה ${labels}. יש להגדיר יועץ מלווה קודם, או לסמן "טרם הוגדר".`;
  }

  function onSaveFieldBulkAware(schoolId, field, value) {
    const guarded = field === "client_status" || field === "service_type";
    if (guarded) {
      const missing = missingActiveAdvisorTypes(schoolId, { [field]: value });
      if (missing.length) { setAdvisorGapNotice(advisorGapMessage(schoolId, missing, field)); return; }
    }
    const prevValue = (yearAdminData[schoolId] || {})[field] ?? null;
    saveYearAdminField(schoolId, field, value);
    if (!bulkEditMode || bulkSelection.field !== field) return;
    let otherSchoolIds = [...bulkSelection.schoolIds].filter(id => id !== schoolId);
    let skippedCount = 0;
    if (guarded) {
      const allowed = otherSchoolIds.filter(id => missingActiveAdvisorTypes(id, { [field]: value }).length === 0);
      skippedCount = otherSchoolIds.length - allowed.length;
      otherSchoolIds = allowed;
    }
    if (otherSchoolIds.length === 0) {
      if (skippedCount) setAdvisorGapNotice(`השינוי לא הוחל על ${skippedCount} בתי ספר נוספים שנבחרו: לקוח פעיל חייב יועץ מלווה לפי סוג השירות.`);
      return;
    }
    setBulkConfirm({ domain: "year_admin", field, value, editedSchoolId: schoolId, editedPrevValue: prevValue, otherSchoolIds, skippedCount });
  }

  function onSaveSchoolFieldBulkAware(schoolId, field, value) {
    const prevValue = schools.find(s => s.id === schoolId)?.[field] ?? null;
    saveSchoolField(schoolId, field, value);
    if (!bulkEditMode || bulkSelection.field !== field) return;
    const otherSchoolIds = [...bulkSelection.schoolIds].filter(id => id !== schoolId);
    if (otherSchoolIds.length === 0) return;
    setBulkConfirm({ domain: "school", field, value, editedSchoolId: schoolId, editedPrevValue: prevValue, otherSchoolIds });
  }

  // Advisor cells are additive-only in bulk mode: only a newly-ADDED advisor (not a removal)
  // offers to propagate, and only the other selected cells actually missing that advisor get
  // touched server-side (the bulk-assign endpoint itself also no-ops on ones that already have it).
  function onAdvisorSearchChangeBulkAware(schoolId, serviceType, newIds) {
    const advisorKey = `advisor_${serviceType}`;
    const listField = ADVISOR_FIELD_TO_LIST_FIELD[advisorKey];
    const school = schools.find(s => s.id === schoolId);
    const oldIds = (school?.[listField] || []).map(a => a.id);
    const addedIds = newIds.filter(id => !oldIds.includes(id));
    if (newIds.length === 0 && missingActiveAdvisorTypes(schoolId, {}, { [serviceType]: [] }).includes(serviceType)) {
      setAdvisorGapNotice(advisorGapMessage(schoolId, [serviceType], "advisor"));
      return;
    }
    saveTypedAdvisorIds(schoolId, serviceType, newIds);
    if (!bulkEditMode || bulkSelection.field !== advisorKey || addedIds.length !== 1) return;
    const otherSchoolIds = [...bulkSelection.schoolIds].filter(id => id !== schoolId);
    if (otherSchoolIds.length === 0) return;
    setBulkConfirm({
      domain: "advisor", serviceType, advisorId: addedIds[0], advisorListField: listField,
      editedSchoolId: schoolId, otherSchoolIds,
    });
  }

  function applyPendingResult(updated) {
    const byId = Object.fromEntries((updated || []).map(u => [u.school_id, u.advisor_pending_types]));
    setSchools(prev => prev.map(s => (s.id in byId ? { ...s, advisor_pending_types: byId[s.id] } : s)));
  }

  // "טרם הוגדר" in a grid advisor cell: the advisors of that type are removed first (the server
  // marks only a type with no advisor), then the mark is saved; in bulk mode it is offered to the
  // other selected cells too.
  async function onAdvisorPendingBulkAware(schoolId, serviceType, on) {
    const school = schools.find(s => s.id === schoolId);
    const listField = ADVISOR_FIELD_TO_LIST_FIELD[`advisor_${serviceType}`];
    const yad = yearAdminData[schoolId] || {};
    if (!on && !(school?.[listField] || []).length && yad.client_status === "active"
        && activeServiceTypes(yad.service_type).includes(serviceType)) {
      setAdvisorGapNotice(`לא ניתן לבטל את "טרם הוגדר" של ${school?.name || "בית הספר"}: לקוח פעיל חייב יועץ מלווה. יש לבחור יועץ במקום.`);
      return;
    }
    try {
      if (on && (school?.[listField] || []).length) await saveTypedAdvisorIds(schoolId, serviceType, []);
      const res = await axios.put("/schools/advisor-pending",
        { school_ids: [schoolId], advisor_type: serviceType, pending: on }, surface("admin_grid"));
      applyPendingResult(res.data.updated);
    } catch {
      loadSchools();
      return;
    }
    const advisorKey = `advisor_${serviceType}`;
    if (!on || !bulkEditMode || bulkSelection.field !== advisorKey) return;
    const otherSchoolIds = [...bulkSelection.schoolIds].filter(id => id !== schoolId);
    if (otherSchoolIds.length === 0) return;
    setBulkConfirm({ domain: "advisor_pending", serviceType, editedSchoolId: schoolId, otherSchoolIds });
  }

  function bulkConfirmMessage(confirm) {
    const n = confirm.otherSchoolIds.length;
    if (confirm.domain === "advisor") return `להוסיף יועץ זה גם ל-${n} בתי ספר נוספים (בנוסף ליועצים הקיימים)?`;
    if (confirm.domain === "advisor_pending") return `לסמן "טרם הוגדר" גם ב-${n} בתי ספר נוספים? (בתי ספר שכבר יש להם יועץ מסוג זה ידולגו)`;
    const skipped = confirm.skippedCount
      ? ` (${confirm.skippedCount} בתי ספר נוספים שנבחרו ידולגו: לקוח פעיל חייב יועץ מלווה)`
      : "";
    return `להחיל שינוי זה גם על ${n} בתי ספר נוספים?${skipped}`;
  }

  function openMeetingPlan(schoolId) {
    const sel = bulkEditMode && bulkSelection.field === "meeting_plan" && bulkSelection.schoolIds.has(schoolId)
      ? [...bulkSelection.schoolIds] : [schoolId];
    setMeetingPlanError("");
    setMeetingPlanEdit({ schoolIds: sel, bulk: sel.length > 1 });
  }

  // Many schools at once: only the service types changed in the editor are replaced; "לפי ההקצאה"
  // spreads each school's own allocation (a school without one keeps that type as it was).
  // One bulk PUT with a value per school, undoable like every other bulk overwrite.
  async function applyMeetingPlanBulk(schoolIds, plan, allocationTypes, touchedTypes) {
    const previousValues = schoolIds.map(id => ({ school_id: id, value: (yearAdminData[id] || {}).meeting_plan ?? null }));
    const items = schoolIds.map(id => {
      const yad = yearAdminData[id] || {};
      const next = { ...(yad.meeting_plan || {}), physical: { ...(yad.meeting_plan?.physical || {}) } };
      for (const t of touchedTypes) {
        if (t === "rules") { next.rules = plan?.rules || null; continue; }
        if (t === "separate") { next[SEPARATE_KEY] = !!plan?.[SEPARATE_KEY]; continue; }
        if (allocationTypes.includes(t)) {
          const alloc = yad[`meeting_allocation_${t}`];
          if (alloc) { next[t] = spreadPlan(alloc); next.physical[t] = []; }
        } else {
          next[t] = plan?.[t] || {};
          next.physical[t] = plan?.physical?.[t] || [];
        }
      }
      return { school_id: id, value: normalizePlan(next) };
    });
    setMeetingPlanSaving(true);
    setMeetingPlanError("");
    try {
      const res = await axios.put("/schools/year-admin-data/bulk", {
        field: "meeting_plan", academic_year: adminAcademicYear, items,
      }, surface("admin_bulk"));
      const failedIds = new Set((res.data.failed || []).map(f => f.school_id));
      setYearAdminData(prev => {
        const next = { ...prev };
        for (const it of items) {
          if (!failedIds.has(it.school_id)) next[it.school_id] = { ...(next[it.school_id] || {}), school_id: it.school_id, meeting_plan: it.value };
        }
        return next;
      });
      const okCount = items.length - failedIds.size;
      setBulkUndo({
        kind: "overwrite", domain: "year_admin", field: "meeting_plan", academic_year: adminAcademicYear,
        previousValues: previousValues.filter(pv => !failedIds.has(pv.school_id)),
        message: failedIds.size > 0 ? `עודכן ב-${okCount} בתי ספר, ${failedIds.size} נכשלו — בטל` : `עודכן ב-${okCount} בתי ספר — בטל`,
      });
      setMeetingPlanEdit(null);
    } catch {
      setMeetingPlanError("השמירה נכשלה — נסה שוב.");
    } finally {
      setMeetingPlanSaving(false);
    }
  }

  function saveMeetingPlanEdit(plan, allocationTypes, touchedTypes) {
    const { schoolIds, bulk } = meetingPlanEdit;
    if (bulk) { applyMeetingPlanBulk(schoolIds, plan, allocationTypes, touchedTypes); return; }
    saveYearAdminField(schoolIds[0], "meeting_plan", plan);
    setMeetingPlanEdit(null);
  }

  async function applyBulkConfirm() {
    if (!bulkConfirm) return;
    const confirm = bulkConfirm;
    setBulkConfirm(null);
    setBulkApplying(true);
    try {
      if (confirm.domain === "advisor_pending") {
        const res = await axios.put("/schools/advisor-pending",
          { school_ids: confirm.otherSchoolIds, advisor_type: confirm.serviceType, pending: true }, surface("admin_bulk"));
        applyPendingResult(res.data.updated);
        const skipped = (res.data.skipped_with_advisor || []).length;
        if (skipped) setAdvisorGapNotice(`${skipped} בתי ספר נוספים שנבחרו דולגו: כבר יש להם יועץ מלווה מסוג זה.`);
        return;
      }
      if (confirm.domain === "advisor") {
        const { serviceType, advisorId, advisorListField, otherSchoolIds } = confirm;
        const res = await axios.post(`/schools/advisors/${serviceType}/bulk-assign`, { advisor_id: advisorId, school_ids: otherSchoolIds }, surface("admin_bulk"));
        const newlyAssigned = res.data.newly_assigned || [];
        const advisorUser = users.find(u => u.id === advisorId);
        if (newlyAssigned.length > 0) {
          setSchools(prev => prev.map(s => {
            if (!newlyAssigned.includes(s.id)) return s;
            const current = s[advisorListField] || [];
            if (current.some(a => a.id === advisorId)) return s;
            return { ...s, [advisorListField]: [...current, advisorUser || { id: advisorId }],
              advisor_pending_types: (s.advisor_pending_types || []).filter(t => t !== serviceType) };
          }));
        }
        setBulkUndo({
          kind: "advisor_add", serviceType, advisorId, advisorListField,
          newlyAssignedSchoolIds: newlyAssigned,
          message: newlyAssigned.length > 0 ? `יועץ נוסף ל-${newlyAssigned.length + 1} בתי ספר — בטל` : null,
        });
        return;
      }

      const { domain, field, value, editedSchoolId, editedPrevValue, otherSchoolIds } = confirm;
      const previousValues = [
        { school_id: editedSchoolId, value: editedPrevValue },
        ...otherSchoolIds.map(id => ({
          school_id: id,
          value: domain === "year_admin" ? ((yearAdminData[id] || {})[field] ?? null) : (schools.find(s => s.id === id)?.[field] ?? null),
        })),
      ];

      if (domain === "year_admin") {
        setYearAdminData(prev => {
          const next = { ...prev };
          for (const id of otherSchoolIds) next[id] = { ...(next[id] || {}), school_id: id, [field]: value };
          return next;
        });
        const res = await axios.put("/schools/year-admin-data/bulk", {
          field, academic_year: adminAcademicYear, items: otherSchoolIds.map(id => ({ school_id: id, value })),
        }, surface("admin_bulk"));
        const failedIds = new Set((res.data.failed || []).map(f => f.school_id));
        if (failedIds.size > 0) {
          setYearAdminData(prev => {
            const next = { ...prev };
            for (const pv of previousValues) if (failedIds.has(pv.school_id)) next[pv.school_id] = { ...(next[pv.school_id] || {}), [field]: pv.value };
            return next;
          });
        }
        const succeededIds = otherSchoolIds.filter(id => !failedIds.has(id));
        setBulkUndo({
          kind: "overwrite", domain, field, academic_year: adminAcademicYear,
          previousValues: previousValues.filter(pv => pv.school_id === editedSchoolId || succeededIds.includes(pv.school_id)),
          message: failedIds.size > 0
            ? `עודכן ב-${succeededIds.length + 1} בתי ספר, ${failedIds.size} נכשלו — בטל`
            : `עודכן ב-${succeededIds.length + 1} בתי ספר — בטל`,
        });
      } else {
        setSchools(prev => prev.map(s => (otherSchoolIds.includes(s.id) ? { ...s, [field]: value } : s)));
        const res = await axios.put("/schools/bulk-field", { field, items: otherSchoolIds.map(id => ({ school_id: id, value })) }, surface("admin_bulk"));
        const failedIds = new Set((res.data.failed || []).map(f => f.school_id));
        if (failedIds.size > 0) {
          setSchools(prev => prev.map(s => {
            const pv = previousValues.find(p => p.school_id === s.id);
            return failedIds.has(s.id) && pv ? { ...s, [field]: pv.value } : s;
          }));
        }
        const succeededIds = otherSchoolIds.filter(id => !failedIds.has(id));
        setBulkUndo({
          kind: "overwrite", domain, field,
          previousValues: previousValues.filter(pv => pv.school_id === editedSchoolId || succeededIds.includes(pv.school_id)),
          message: failedIds.size > 0
            ? `עודכן ב-${succeededIds.length + 1} בתי ספר, ${failedIds.size} נכשלו — בטל`
            : `עודכן ב-${succeededIds.length + 1} בתי ספר — בטל`,
        });
      }
    } catch {
      if (confirm.domain === "year_admin") loadYearAdminData(adminAcademicYear);
      else loadSchools();
    } finally {
      setBulkApplying(false);
    }
  }

  async function undoBulkAction() {
    if (!bulkUndo) return;
    const undo = bulkUndo;
    setBulkUndo(null);
    if (undo.kind === "overwrite") {
      if (undo.domain === "year_admin") {
        setYearAdminData(prev => {
          const next = { ...prev };
          for (const pv of undo.previousValues) next[pv.school_id] = { ...(next[pv.school_id] || {}), [undo.field]: pv.value };
          return next;
        });
        try {
          await axios.put("/schools/year-admin-data/bulk", { field: undo.field, academic_year: undo.academic_year, items: undo.previousValues }, surface("admin_undo"));
        } catch {
          loadYearAdminData(adminAcademicYear);
        }
      } else {
        setSchools(prev => prev.map(s => {
          const pv = undo.previousValues.find(p => p.school_id === s.id);
          return pv ? { ...s, [undo.field]: pv.value } : s;
        }));
        try {
          await axios.put("/schools/bulk-field", { field: undo.field, items: undo.previousValues }, surface("admin_undo"));
        } catch {
          loadSchools();
        }
      }
    } else if (undo.kind === "advisor_add" && undo.newlyAssignedSchoolIds.length > 0) {
      setSchools(prev => prev.map(s => (undo.newlyAssignedSchoolIds.includes(s.id)
        ? { ...s, [undo.advisorListField]: (s[undo.advisorListField] || []).filter(a => a.id !== undo.advisorId) }
        : s)));
      try {
        await axios.post(`/schools/advisors/${undo.serviceType}/bulk-unassign`, {
          advisor_id: undo.advisorId, school_ids: undo.newlyAssignedSchoolIds,
        }, surface("admin_undo"));
      } catch {
        loadSchools();
      }
    }
  }
  // --- End bulk column edit --------------------------------------------------------------

  async function loadQuarterlyNotesSummary(schoolIds) {
    if (!schoolIds || schoolIds.length === 0) return;
    try {
      const { data } = await axios.post("/schools/notes/quarterly-summary/batch", { school_ids: schoolIds });
      setQuarterlyNotesSummary(data && typeof data === "object" ? data : {});
    } catch {
      setQuarterlyNotesSummary({});
    }
  }

  async function createQuarterlyNote(schoolId, quarter, content) {
    try {
      const { data } = await axios.post(`/schools/${schoolId}/notes`, { note_type: "quarterly", quarter: Number(quarter), content });
      setQuarterlyNotesSummary(prev => ({
        ...prev,
        [schoolId]: {
          ...(prev[schoolId] || {}),
          [quarter]: { count: 1, latest_segment: { ...data, author_name: myFullName, author_role: myRole } },
        },
      }));
    } catch {
      alert("שמירת ההערה נכשלה — נסה שוב");
    }
  }

  async function saveQuarterlyNoteEdit(schoolId, segmentId, quarter, content) {
    try {
      await axios.patch(`/schools/${schoolId}/notes/segments/${segmentId}`, { content });
      setQuarterlyNotesSummary(prev => ({
        ...prev,
        [schoolId]: {
          ...(prev[schoolId] || {}),
          [quarter]: {
            ...(prev[schoolId]?.[quarter] || { count: 1 }),
            latest_segment: { ...(prev[schoolId]?.[quarter]?.latest_segment || {}), content },
          },
        },
      }));
    } catch {
      alert("עריכת ההערה נכשלה — אין הרשאה או שגיאה זמנית");
    }
  }

  function openContractUpload(schoolId) {
    setUploadingContractFor(schoolId);
    adminContractInputRef.current?.click();
  }

  async function downloadControlLetterFile(schoolId, divisionType, kind, fileName) {
    try {
      const res = await axios.get(`/schools/${schoolId}/control-letters/${divisionType}/${kind}-file`, {
        params: { academic_year: adminAcademicYear },
        responseType: "blob",
      });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = fileName || "control-letter.pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoking at once can cancel the download in some browsers.
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      window.alert("הורדת הקובץ נכשלה — נסו שוב בעוד רגע");
    }
  }

  async function handleContractFileChange(e) {
    const file = e.target.files?.[0];
    const schoolId = uploadingContractFor;
    e.target.value = "";
    setUploadingContractFor(null);
    if (!file || !schoolId) return;
    const formData = new FormData();
    formData.append("file", file);
    try {
      const res = await axios.post(`/schools/${schoolId}/year-admin-data/contract-file`, formData, {
        params: { academic_year: adminAcademicYear },
      });
      setYearAdminData(prev => ({ ...prev, [schoolId]: { ...(prev[schoolId] || {}), ...res.data } }));
    } catch {
      // A silent failure hid for months that no contract upload ever worked.
      window.alert("העלאת קובץ החוזה נכשלה — נסו שוב בעוד רגע");
    }
  }

  async function downloadContractFile(schoolId) {
    try {
      const res = await axios.get(`/schools/${schoolId}/year-admin-data/contract-file`, {
        params: { academic_year: adminAcademicYear },
        responseType: "blob",
      });
      const filename = yearAdminData[schoolId]?.contract_file_name || "contract";
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoking at once can cancel the download in some browsers.
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      window.alert("הורדת הקובץ נכשלה — נסו שוב בעוד רגע");
    }
  }

  useEffect(() => {
    function handler(e) { if (schoolFormDotsRef.current && !schoolFormDotsRef.current.contains(e.target)) setShowSchoolFormDots(false); }
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  // When "היועצים המלווים שנבחרו" mode is active, keep restrict_access_to in sync with the
  // union of the 3 typed advisor lists.
  useEffect(() => {
    if (!accessLinkedToAdvisors) return;
    setSchoolForm(p => ({ ...p, restrict_access_to: draftLinkedAdvisorIds.length > 0 ? draftLinkedAdvisorIds : null }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftTypedAdvisorIds, accessLinkedToAdvisors]);

  async function loadSchools() {
    setLoadingSchools(true);
    try {
      const res = await axios.get("/schools/?include_deleted=true");
      setSchools(Array.isArray(res.data) ? res.data : []);
    } finally {
      setLoadingSchools(false);
    }
  }

  async function restoreSchool(schoolId) {
    const school = schools.find(s => s.id === schoolId);
    try {
      await axios.post(`/schools/${schoolId}/restore`);
      await loadSchools();
      if (school?.name) setRestoreSuccessSchoolName(school.name);
    } catch {
      alert("שגיאה בשחזור בית הספר — נסה שוב");
    }
  }

  async function loadUsers() {
    setLoadingUsers(true);
    try {
      const [usersRes, countsRes, voicenterSettingsRes] = await Promise.all([
        axios.get("/schools/users/all"),
        axios.get("/schools/permissions/overrides/counts").catch(() => ({ data: {} })),
        axios.get("/calls/settings").catch(() => ({ data: { enabled: false } })),
      ]);
      setUsers(Array.isArray(usersRes.data) ? usersRes.data : []);
      setOverrideCounts(countsRes.data || {});
      const enabled = !!voicenterSettingsRes.data?.enabled;
      setVoicenterEnabled(enabled);
      if (enabled) {
        const [repsRes, mappingsRes] = await Promise.all([
          axios.get("/calls/known-reps").catch(() => ({ data: [] })),
          axios.get("/calls/mappings").catch(() => ({ data: [] })),
        ]);
        setVoicenterKnownReps(Array.isArray(repsRes.data) ? repsRes.data : []);
        setVoicenterMappings(Array.isArray(mappingsRes.data) ? mappingsRes.data : []);
      }
    } finally {
      setLoadingUsers(false);
    }
  }

  // Separate from loadUsers (which is gated by users.length === 0 so it doesn't refetch the
  // whole user list on every tab visit): known-reps/mappings reflect live call activity (a
  // test call just made to a newly-connected line, for example) and must refresh every time
  // the tab is opened, not just once per page load — otherwise a freshly-seen line/rep never
  // shows up in the picker until a full page reload.
  async function refreshCallsMappingData() {
    try {
      const settingsRes = await axios.get("/calls/settings").catch(() => ({ data: { enabled: false } }));
      const enabled = !!settingsRes.data?.enabled;
      setVoicenterEnabled(enabled);
      if (enabled) {
        const [repsRes, mappingsRes] = await Promise.all([
          axios.get("/calls/known-reps").catch(() => ({ data: [] })),
          axios.get("/calls/mappings").catch(() => ({ data: [] })),
        ]);
        setVoicenterKnownReps(Array.isArray(repsRes.data) ? repsRes.data : []);
        setVoicenterMappings(Array.isArray(mappingsRes.data) ? mappingsRes.data : []);
      }
    } catch {
      /* non-fatal — picker just keeps showing whatever it already had */
    }
  }

  async function loadVoicenterMappings() {
    try {
      const res = await axios.get("/calls/mappings");
      setVoicenterMappings(Array.isArray(res.data) ? res.data : []);
    } catch {
      /* non-fatal */
    }
  }

  async function saveUserVoicenterMapping(u, newCodes) {
    const current = voicenterMappings.filter(m => m.advisor_id === u.id);
    const currentCodes = current.map(m => m.representative_code);
    const added = newCodes.filter(c => !currentCodes.includes(c));
    const removed = current.filter(m => !newCodes.includes(m.representative_code));
    try {
      for (const code of added) {
        const rep = voicenterKnownReps.find(r => r.representative_code === code);
        await axios.post("/calls/mappings", {
          representative_code: code,
          representative_name: rep?.representative_name || null,
          advisor_id: u.id,
        });
      }
      for (const m of removed) {
        await axios.delete(`/calls/mappings/${m.id}`);
      }
    } finally {
      // A code added here may have been reassigned away from another user (upsert is keyed
      // by representative_code, not advisor_id) — refetch the full list so that user's row
      // updates too, not just this one.
      loadVoicenterMappings();
    }
  }

  function loadAccountsDraft(schoolId, year) {
    return axios.get(`/schools/${schoolId}/gefen-accounts`, { params: { academic_year: year } }).then(res => {
      const draft = accountsDraftFromView(res.data);
      setOriginalAccountsDraft(draft);
      setAccountsDraft(draft);
    }).catch(() => {});
  }

  async function saveSchool(opts) {
    const confirmRemoval = opts?.confirmRemoval === true;
    setTriedSave(true);
    setSchoolConflict(null);
    if (!schoolForm.name || validateSymbol(schoolForm.symbol) || !isValidFoundedYear(schoolForm.founded_year)) return;
    if (!editingSchool && schools.some(s => s.symbol === schoolForm.symbol)) return;
    const requiredServiceTypes = activeServiceTypes(yearAdminForm.service_type);
    const pendingDraft = schoolForm.advisor_pending_types || [];
    if (yearAdminForm.client_status === "active"
        && requiredServiceTypes.some(t => draftTypedAdvisorIds[t].length === 0 && !pendingDraft.includes(t))) return;
    // "טרם הוגדר" is kept only for a type still without an advisor.
    const pendingToSave = pendingDraft.filter(t => !draftTypedAdvisorIds[t]?.length);
    const pendingPayload = { advisor_pending_types: pendingToSave.length ? pendingToSave : null };
    if (validateCoversList(accountsDraft.map(d => d.covers))) return;
    if (schoolForm.principal_phone && validateSecretaryPhone(schoolForm.principal_phone)) return;
    if (schoolForm.secretary_phone && validateSecretaryPhone(schoolForm.secretary_phone)) return;
    if (schoolForm.finance_contact_phone && validateSecretaryPhone(schoolForm.finance_contact_phone)) return;
    if (effectiveSchoolFormStage === "sheshshnati" && !schoolForm.principal_same_person
        && schoolForm.principal_chativa_phone && validateSecretaryPhone(schoolForm.principal_chativa_phone)) return;
    if (effectiveSchoolFormStage === "sheshshnati" && !schoolForm.secretary_same_person
        && schoolForm.secretary_chativa_phone && validateSecretaryPhone(schoolForm.secretary_chativa_phone)) return;
    if (effectiveSchoolFormStage === "sheshshnati" && !schoolForm.finance_same_person
        && schoolForm.finance_contact_chativa_phone && validateSecretaryPhone(schoolForm.finance_contact_chativa_phone)) return;
    if (schoolForm.school_phone && validateSchoolPhone(schoolForm.school_phone)) return;
    const requiredSlots = slotsForSchool({ ...schoolForm, stage: effectiveSchoolFormStage }, yearAdminForm.service_type);
    if (requiredSlots.some(slot => !schoolForm.meeting_coordinators?.[slot])) return;
    const phoneDupes = duplicatePhonesToConfirm(editingSchool, { ...schoolForm, stage: effectiveSchoolFormStage });
    if (phoneDupes.length && phoneDupConfirmedRef.current !== duplicatePhonesKey(phoneDupes)) {
      setPhoneDupPrompt(phoneDupes);
      return false;
    }
    // Different גפן and שוטף coordinators: one combined meeting or separate ones? (work plan)
    let yaForm = yearAdminForm;
    if (opts?.markSeparate) {
      yaForm = { ...yearAdminForm, meeting_plan: { ...(yearAdminForm.meeting_plan || {}), [SEPARATE_KEY]: true } };
      setYearAdminForm(yaForm);
    } else if (!yearAdminLocked && separateAskedForRef.current !== JSON.stringify(schoolForm.meeting_coordinators || {})
        && shouldAskSeparateMeetings({
          before: editingSchool, after: { ...schoolForm, stage: effectiveSchoolFormStage },
          serviceType: yearAdminForm.service_type, plan: yearAdminForm.meeting_plan,
        })) {
      setSeparatePrompt(true);
      return false;
    }
    // "אותו X לשתי החטיבות" — the חט"ב fields are hidden in the UI, so keep them in sync
    // with the חט"ע ones rather than sending stale/blank data.
    const chativaSync = {
      ...((effectiveSchoolFormStage === "sheshshnati" && schoolForm.principal_same_person)
        ? {
            principal_chativa_name: schoolForm.principal_name,
            principal_chativa_phone: schoolForm.principal_phone,
            principal_chativa_email: schoolForm.principal_email,
            principal_chativa_day_off: schoolForm.principal_day_off,
          }
        : {}),
      ...((effectiveSchoolFormStage === "sheshshnati" && schoolForm.secretary_same_person)
        ? {
            secretary_chativa_name: schoolForm.secretary_name,
            secretary_chativa_phone: schoolForm.secretary_phone,
            secretary_chativa_email: schoolForm.secretary_email,
            secretary_chativa_day_off: schoolForm.secretary_day_off,
          }
        : {}),
      ...((effectiveSchoolFormStage === "sheshshnati" && schoolForm.finance_same_person)
        ? {
            finance_contact_chativa_name: schoolForm.finance_contact_name,
            finance_contact_chativa_phone: schoolForm.finance_contact_phone,
            finance_contact_chativa_email: schoolForm.finance_contact_email,
            finance_contact_chativa_day_off: schoolForm.finance_contact_day_off,
          }
        : {}),
    };
    // Legacy single-value mirror — schools_router.py's create_school still requires the old
    // `meeting_coordinator` field until every surface (incl. AddSchoolPage.jsx + Excel import)
    // is off it; any one assigned slot satisfies that check. Safe to drop once retired there.
    const legacyCoordinatorSync = { meeting_coordinator: Object.values(schoolForm.meeting_coordinators || {}).find(Boolean) || null };
    const studentCountValue = schoolForm.student_count === "" || schoolForm.student_count == null
      ? null
      : parseInt(schoolForm.student_count, 10);
    setSavingSchool(true);
    try {
      if (editingSchool && !accountsDraftEqual(accountsDraft, originalAccountsDraft)) {
        // Removing an account (or changing its kind) needs an explicit confirmation first.
        const removed = removedAccounts(originalAccountsDraft, accountsDraft);
        if (removed.length && !confirmRemoval) {
          setAccountsRemovalPrompt({ removed });
          return false;
        }
        // Accounts first: a refused change stops the save before anything else is written.
        try {
          await axios.put(`/schools/${editingSchool.id}/accounts`,
            { ...accountsPayload(accountsDraft), confirm_removal: confirmRemoval },
            { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("admin_modal") });
          const catalog = await axios.get(`/schools/${editingSchool.id}/accounts`);
          setSchoolAccounts(prev => ({ ...prev, [editingSchool.id]: catalog.data || [] }));
        } catch (err) {
          const detail = err.response?.data?.detail;
          // The server found a removal the modal didn't (the year's list changed meanwhile).
          if (detail?.code === "confirm_removal") {
            setAccountsRemovalPrompt({ removed: detail.removed || [] });
            return false;
          }
          window.alert(typeof detail === "string" ? detail : "שגיאה בשמירת חשבונות הגפן");
          return false;
        }
      }
      if (editingSchool) {
        // Apply only the net advisor changes per type (adds before removes, so the backend's
        // "last advisor" guard never sees a false zero-advisor state) — this is what keeps
        // notifications limited to real, saved changes instead of every click. Each typed
        // assign/unassign call also keeps the general advisor_schools access table in sync
        // server-side, so there's no separate flat-advisor diff to send here anymore.
        try {
          for (const t of ["gefen", "current", "district"]) {
            const addedT = draftTypedAdvisorIds[t].filter(id => !originalTypedAdvisorIds[t].includes(id));
            const removedT = originalTypedAdvisorIds[t].filter(id => !draftTypedAdvisorIds[t].includes(id));
            for (const id of addedT) {
              await axios.post(`/schools/${editingSchool.id}/advisors/${t}`, { advisor_id: id }, surface("admin_modal"));
            }
            for (const id of removedT) {
              await axios.delete(`/schools/${editingSchool.id}/advisors/${t}/${id}`, surface("admin_modal"));
            }
          }
        } catch (err) {
          window.alert(err.response?.data?.detail || "שגיאה בעדכון היועצים המלווים");
          return false;
        }
        await axios.put(`/schools/${editingSchool.id}`, { ...schoolForm, ...chativaSync, ...legacyCoordinatorSync, student_count: studentCountValue, founded_year: foundedYearForApi(schoolForm.founded_year), ...pendingPayload }, surface("admin_modal"));
        // Only when this school's ליווי row actually loaded, and only the changed fields —
        // see yearAdminOriginal. While loading/failed the fields are locked and nothing is sent.
        if (yearAdminLoadState === "loaded" && yearAdminLoadForRef.current === editingSchool.id) {
          const yearAdminDiff = yearAdminFormDiff(yaForm, yearAdminOriginal);
          if (Object.keys(yearAdminDiff).length > 0) {
            await axios.put(`/schools/${editingSchool.id}/year-admin-data`, yearAdminDiff, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("admin_modal") });
          }
        }
        try {
          const res = await axios.get(`/schools/${editingSchool.id}/advisors`);
          setSchoolAdvisors(prev => ({ ...prev, [editingSchool.id]: res.data || [] }));
        } catch {
          // non-fatal — schoolAdvisors just stays at its previous value until next reload
        }
        setOriginalTypedAdvisorIds(draftTypedAdvisorIds);
      } else {
        let res;
        try {
          res = await axios.post("/schools/", { ...schoolForm, ...chativaSync, ...legacyCoordinatorSync, stage: null, student_count: studentCountValue, founded_year: foundedYearForApi(schoolForm.founded_year), ...pendingPayload }, surface("admin_modal"));
        } catch (err) {
          const detail = err?.response?.data?.detail;
          if (err?.response?.status === 409 && detail?.code === "duplicate_symbol") {
            setSchoolConflict(detail);
            return false;
          }
          throw err;
        }
        const newId = res.data.id;
        if (accountsDraft.length > 0) {
          await axios.put(`/schools/${newId}/accounts`, accountsPayload(accountsDraft), { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("admin_modal") });
        }
        for (const t of ["gefen", "current", "district"]) {
          for (const advisorId of draftTypedAdvisorIds[t]) {
            await axios.post(`/schools/${newId}/advisors/${t}`, { advisor_id: advisorId }, surface("admin_modal"));
          }
        }
        await axios.put(`/schools/${newId}/year-admin-data`, yaForm, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("admin_modal") });
      }
      setShowSchoolForm(false);
      setEditingSchool(null);
      setSchoolForm(EMPTY_FORM);
      setDraftTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
      setOriginalTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
      resetYearAdminForm();
      setAccountsDraft([]);
      setOriginalAccountsDraft([]);
      setTriedSave(false);
      await loadSchools();
      return true;
    } finally {
      setSavingSchool(false);
    }
  }

  async function deleteSchool(id) {
    if (!window.confirm("למחוק את בית הספר? בית הספר יוסר מרשימת הלקוחות. הפגישות והנתונים שלו לא נמחקים: הוא יחזור למאגר בתי הספר (או לסל המחזור, אם אינו במאגר), ואפשר להחזיר אותו.")) return;
    const school = schools.find(s => s.id === id);
    const res = await axios.delete(`/schools/${id}`);
    await loadSchools();
    const status = res.data?.status;
    setRemovedInfo({ schoolName: school?.name || "", ...(status === "directory" ? { directoryCount: 1 } : { recycleCount: 1 }) });
  }

  function startEdit(school) {
    setAccessLinkedToAdvisors(false);
    setEditingSchool(school);
    setOriginalAccountsDraft([]);
    setAccountsDraft([]);
    loadAccountsDraft(school.id, DEFAULT_ACADEMIC_YEAR);
    setSchoolForm({
      name: school.name || "",
      symbol: school.symbol || "",
      city: school.city || "",
      authority: school.authority || "",
      stage: school.stage || "",
      ministry_stage: school.ministry_stage || "",
      ministry_stage_other_text: school.ministry_stage_other_text || "",
      finance_software: school.finance_software || "",
      finance_software_other_text: school.finance_software_other_text || "",
      principal_name: school.principal_name || "",
      principal_phone: school.principal_phone || "",
      principal_email: school.principal_email || "",
      secretary_name: school.secretary_name || "",
      secretary_phone: school.secretary_phone || "",
      secretary_email: school.secretary_email || "",
      finance_contact_name: school.finance_contact_name || "",
      finance_contact_phone: school.finance_contact_phone || "",
      finance_contact_email: school.finance_contact_email || "",
      school_phone: school.school_phone || "",
      address: school.address || "",
      district: school.district || "",
      restrict_access_to: school.restrict_access_to || null,
      extra_contacts: school.extra_contacts || [],
      principal_day_off: school.principal_day_off || [],
      secretary_day_off: school.secretary_day_off || [],
      finance_contact_day_off: school.finance_contact_day_off || [],
      meeting_coordinator: school.meeting_coordinator || null,
      meeting_coordinators: school.meeting_coordinators || {},
      gefen_files_responsible: school.gefen_files_responsible || {},
      principal_chativa_name: school.principal_chativa_name || "",
      principal_chativa_phone: school.principal_chativa_phone || "",
      principal_chativa_email: school.principal_chativa_email || "",
      principal_chativa_day_off: school.principal_chativa_day_off || [],
      principal_same_person: school.principal_same_person !== false,
      secretary_chativa_name: school.secretary_chativa_name || "",
      secretary_chativa_phone: school.secretary_chativa_phone || "",
      secretary_chativa_email: school.secretary_chativa_email || "",
      secretary_chativa_day_off: school.secretary_chativa_day_off || [],
      secretary_same_person: school.secretary_same_person !== false,
      finance_contact_chativa_name: school.finance_contact_chativa_name || "",
      finance_contact_chativa_phone: school.finance_contact_chativa_phone || "",
      finance_contact_chativa_email: school.finance_contact_chativa_email || "",
      finance_contact_chativa_day_off: school.finance_contact_chativa_day_off || [],
      finance_same_person: school.finance_same_person !== false,
      education_authority: school.education_authority || "",
      sector: school.sector || "",
      supervision: school.supervision || "",
      grade_levels: school.grade_levels || [],
      study_days: school.study_days || [],
      student_count: school.student_count ?? "",
      ...Object.fromEntries(PROFILE_FIELD_KEYS.map(k => [k, school[k] == null ? "" : String(school[k])])),
      advisor_pending_types: school.advisor_pending_types || [],
    });
    setTriedSave(false);
    setSchoolConflict(null);
    setShowSchoolForm(true);
    window.scrollTo({ top: 0, behavior: "smooth" });
    axios.get(`/schools/${school.id}/advisors`).then(res => {
      setSchoolAdvisors(prev => ({ ...prev, [school.id]: res.data || [] }));
    }).catch(() => {});
    // Clear the previous school's ליווי values immediately and lock the fields until this
    // school's row arrives (a late response for another school is ignored).
    yearAdminLoadForRef.current = school.id;
    setYearAdminForm(EMPTY_YEAR_ADMIN_FORM);
    setYearAdminOriginal(null);
    setYearAdminLoadState("loading");
    axios.get(`/schools/${school.id}/year-admin-data`, { params: { academic_year: DEFAULT_ACADEMIC_YEAR } })
      .then(res => {
        if (yearAdminLoadForRef.current !== school.id) return;
        const loaded = { ...EMPTY_YEAR_ADMIN_FORM, ...(res.data && typeof res.data === "object" ? res.data : {}) };
        setYearAdminForm(loaded);
        setYearAdminOriginal(loaded);
        setYearAdminLoadState("loaded");
        setYearAdminLoadVersion(v => v + 1);
      })
      .catch(() => {
        if (yearAdminLoadForRef.current !== school.id) return;
        setYearAdminLoadState("failed");
      });
    Promise.allSettled([
      axios.get(`/schools/${school.id}/advisors/gefen`),
      axios.get(`/schools/${school.id}/advisors/current`),
      axios.get(`/schools/${school.id}/advisors/district`),
    ]).then(([g, c, d]) => {
      const ids = {
        gefen: g.status === "fulfilled" ? (g.value.data || []).map(a => a.id) : [],
        current: c.status === "fulfilled" ? (c.value.data || []).map(a => a.id) : [],
        district: d.status === "fulfilled" ? (d.value.data || []).map(a => a.id) : [],
      };
      setDraftTypedAdvisorIds(ids);
      setOriginalTypedAdvisorIds(ids);
    });
    // Needed by the save handler's sheshshnati division-account completion check
    // (see handleSaveSchool) — fetched here (not just lazily on row-expand) so it's
    // available even if the admin edits a school without ever expanding its row.
    axios.get(`/schools/${school.id}/accounts`).then(res => {
      setSchoolAccounts(prev => ({ ...prev, [school.id]: res.data || [] }));
    }).catch(() => {});
    loadUsers();
  }

  async function handleDeleteConfirmed() {
    if (!editingSchool) return;
    setDeletingSchool(true);
    const schoolName = editingSchool.name;
    try {
      const res = await axios.delete(`/schools/${editingSchool.id}`);
      const status = res.data?.status;
      setShowDeleteConfirm(false);
      setShowSchoolForm(false);
      setEditingSchool(null);
      setSchoolForm(EMPTY_FORM);
      resetYearAdminForm();
      setAccountsDraft([]);
      setOriginalAccountsDraft([]);
      await loadSchools();
      setRemovedInfo({ schoolName, ...(status === "directory" ? { directoryCount: 1 } : { recycleCount: 1 }) });
    } finally {
      setDeletingSchool(false);
    }
  }

  function openNewForm() {
    setEditingSchool(null);
    setSchoolForm(EMPTY_FORM);
    setAccountsDraft([]);
    setOriginalAccountsDraft([]);
    setTriedSave(false);
    setAccessLinkedToAdvisors(false);
    setDraftTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
    setOriginalTypedAdvisorIds(EMPTY_TYPED_ADVISOR_IDS);
    resetYearAdminForm();
    setYearAdminLoadVersion(v => v + 1);
    setSchoolConflict(null);
    setShowSchoolForm(true);
    loadUsers();
  }

  const ROLE_LABELS = { owner: "בעלים", manager: "מנהל", advisor: "יועץ" };

  function requestRoleChange(u, newRole) {
    if (newRole === u.role) return;
    setRoleChangeConfirm({ userId: u.id, userName: u.full_name || u.email, oldRole: u.role, newRole });
  }

  async function confirmRoleChange() {
    if (!roleChangeConfirm) return;
    const { userId, newRole } = roleChangeConfirm;
    setRoleChangeConfirm(null);
    setRoleError("");
    try {
      await axios.patch(`/schools/users/${userId}/role`, { role: newRole });
      await loadUsers();
    } catch (err) {
      const detail = err?.response?.data?.detail || "שגיאה בשינוי תפקיד";
      setRoleError(detail);
    }
  }

  function startEditUser(u) {
    setEditingUser(u);
    setEditingUserName(u.full_name || "");
  }

  async function saveEditUser() {
    if (!editingUser) return;
    setSavingUser(true);
    try {
      await axios.patch(`/schools/users/${editingUser.id}`, { full_name: editingUserName });
      setUsers(prev => prev.map(u => u.id === editingUser.id ? { ...u, full_name: editingUserName } : u));
      setEditingUser(null);
    } finally {
      setSavingUser(false);
    }
  }

  async function saveUserDomainsAndLevels(u, control_domains, control_domain_levels) {
    setUsers(prev => prev.map(x => x.id === u.id ? { ...x, control_domains, control_domain_levels } : x));
    try {
      await axios.patch(`/schools/users/${u.id}`, { control_domains, control_domain_levels });
    } catch {
      loadUsers();
    }
  }

  function startEditPhone(u) {
    setPhoneDrafts(p => ({ ...p, [u.id]: u.work_phone || "" }));
    setPhoneEditingIds(prev => new Set(prev).add(u.id));
  }

  function cancelEditPhone(u) {
    setPhoneDrafts(p => { const n = { ...p }; delete n[u.id]; return n; });
    setPhoneErrors(p => { const n = { ...p }; delete n[u.id]; return n; });
    setPhoneEditingIds(prev => { const n = new Set(prev); n.delete(u.id); return n; });
  }

  async function saveUserPhone(u) {
    const draft = phoneDrafts[u.id];
    if (draft === undefined) { cancelEditPhone(u); return; }
    const value = draft.trim();
    if (value !== "" && !WORK_PHONE_REGEX.test(value)) {
      setPhoneErrors(p => ({ ...p, [u.id]: "יש להזין 10 ספרות המתחילות ב-05" }));
      return;
    }
    setPhoneErrors(p => { const n = { ...p }; delete n[u.id]; return n; });
    setPhoneDrafts(p => { const n = { ...p }; delete n[u.id]; return n; });
    setPhoneEditingIds(prev => { const n = new Set(prev); n.delete(u.id); return n; });
    if (value === (u.work_phone || "")) return;
    setUsers(prev => prev.map(x => x.id === u.id ? { ...x, work_phone: value } : x));
    try {
      await axios.patch(`/schools/users/${u.id}`, { work_phone: value });
    } catch {
      loadUsers();
    }
  }

  function formatBirthDate(d) {
    if (!d) return "";
    const [y, m, day] = d.split("-");
    return `${day}/${m}/${y}`;
  }
  // {userId: true} while that row's birth-date field has been cleared but not yet left.
  const birthClearedRef = useRef({});
  function startEditBirthDate(u) {
    setBirthEditingIds(prev => new Set(prev).add(u.id));
  }
  function cancelEditBirthDate(u) {
    setBirthEditingIds(prev => { const n = new Set(prev); n.delete(u.id); return n; });
  }
  async function saveUserBirthDate(u, value) {
    setBirthEditingIds(prev => { const n = new Set(prev); n.delete(u.id); return n; });
    if (value === (u.birth_date || "")) return;
    if (value && (value < "1900-01-01" || value > new Date().toISOString().slice(0, 10))) return;
    setUsers(prev => prev.map(x => x.id === u.id ? { ...x, birth_date: value || null } : x));
    try {
      await axios.patch(`/schools/users/${u.id}`, { birth_date: value || null });
    } catch {
      loadUsers();
    }
  }

  const userColumnDefs = useMemo(
    () => buildUserColumns({ overrideCounts, voicenterMappings }),
    [overrideCounts, voicenterMappings],
  );
  // Columns offered in the "עמודות להצגה" picker (drop always-visible + VOICENTER when off).
  const userPickerColumns = useMemo(
    () => userColumnDefs.filter(c =>
      !ALWAYS_VISIBLE_KEYS.has(c.key) && (c.key !== "voicenter" || voicenterEnabled)),
    [userColumnDefs, voicenterEnabled],
  );
  const isUserColVisible = (key) => ALWAYS_VISIBLE_KEYS.has(key) || userColVisible[key] !== false;

  const displayUsers = useMemo(() => {
    const filtered = users.filter(u =>
      userColumnDefs.every(c => matchesUserColumnFilter(u, c, userColFilters[c.key])));
    if (!userSortSpec) return sortByRole(filtered);
    const col = userColumnDefs.find(c => c.key === userSortSpec.key);
    if (!col) return sortByRole(filtered);
    const sorted = [...filtered].sort((a, b) => {
      const av = col.getValue(a), bv = col.getValue(b);
      if (col.kind === "number") return (Number(av) || 0) - (Number(bv) || 0);
      const as = Array.isArray(av) ? av.join(",") : (av ?? "");
      const bs = Array.isArray(bv) ? bv.join(",") : (bv ?? "");
      return String(as).localeCompare(String(bs), "he", { numeric: true });
    });
    return userSortSpec.dir === "asc" ? sorted : sorted.reverse();
  }, [users, userColumnDefs, userColFilters, userSortSpec]);

  function setUserColFilter(key, value) {
    setUserColFilters(prev => {
      const next = { ...prev };
      if (value === null) delete next[key]; else next[key] = value;
      return next;
    });
  }
  function setUserColSort(key, dir) {
    setUserSortSpec(dir ? { key, dir } : null);
  }
  function userTh(key, { center = false } = {}) {
    if (!isUserColVisible(key)) return null;
    const col = userColumnDefs.find(c => c.key === key);
    if (!col) return null;
    return (
      <th key={key} scope="col"
        className={`${center ? "text-center" : "text-right"} px-5 py-3 text-slate-500 font-medium whitespace-nowrap`}>
        <div className={`flex items-center gap-1.5 ${center ? "justify-center" : ""}`}>
          <span>{col.label}</span>
          <ColumnFilterButton
            col={col}
            filter={userColFilters[key]}
            onFilterChange={v => setUserColFilter(key, v)}
            sortDir={userSortSpec?.key === key ? userSortSpec.dir : null}
            onSort={dir => setUserColSort(key, dir)}
          />
        </div>
      </th>
    );
  }

  async function handleDeleteButtonClick(u) {
    setOpenActionsMenu(null);
    try {
      const res = await axios.get(`/schools/users/${u.id}/future-meetings`);
      if (res.data && res.data.length > 0) {
        setUserMeetingsConflict({ user: u, meetings: res.data });
        return;
      }
    } catch {
      // fall through to the sole-schools check if the meetings check itself fails
    }
    await checkSoleSchoolsThenDelete(u);
  }

  async function checkSoleSchoolsThenDelete(u) {
    try {
      const res = await axios.get(`/schools/users/${u.id}/sole-schools`);
      if (res.data && res.data.length > 0) {
        setUserSchoolsConflict({ user: u, schools: res.data });
        return;
      }
    } catch {
      // fall through to the normal delete-confirmation flow if the check itself fails
    }
    setUserToDelete(u);
  }

  async function handleDeleteUser() {
    if (!userToDelete) return;
    setConfirmingUserDelete(true);
    setUserDeleteError("");
    try {
      await axios.delete(`/schools/users/${userToDelete.id}`);
      setUsers(prev => prev.filter(u => u.id !== userToDelete.id));
      setUserToDelete(null);
    } catch (err) {
      setUserDeleteError(err?.response?.data?.detail || "שגיאה במחיקת המשתמש. נסה שנית.");
    } finally {
      setConfirmingUserDelete(false);
    }
  }

  async function inviteUser() {
    if (inviteForm.work_phone && !WORK_PHONE_REGEX.test(inviteForm.work_phone)) {
      setInviteMsg("שגיאה: טלפון עבודה חייב להיות 10 ספרות המתחילות ב-05");
      return;
    }
    setInviting(true);
    setInviteMsg("");
    try {
      await axios.post("/schools/users/invite", inviteForm);
      setInviteMsg("הזמנה נשלחה בהצלחה לאימייל המשתמש");
      setInviteForm({ email: "", full_name: "", role: "advisor", control_domains: [], control_domain_levels: {}, work_phone: "" });
      await loadUsers();
    } catch {
      setInviteMsg("שגיאה בשליחת ההזמנה");
    } finally {
      setInviting(false);
    }
  }

  async function resendInvite(u) {
    setResendingUserId(u.id);
    setResendMsg(null);
    try {
      await axios.post(`/schools/users/${u.id}/resend-invite`);
      setResendMsg({ id: u.id, ok: true });
      setTimeout(() => setResendMsg(null), 4000);
    } catch {
      setResendMsg({ id: u.id, ok: false });
      setTimeout(() => setResendMsg(null), 4000);
    } finally {
      setResendingUserId(null);
    }
  }

  async function resetUserMfa(u) {
    if (!window.confirm(`לאפס אימות דו-שלבי עבור ${u.full_name || u.email}? ${u.full_name || "המשתמש"} יצטרך/תצטרך להגדיר אותו מחדש בכניסה הבאה.`)) return;
    setResettingMfaUserId(u.id);
    try {
      await axios.post(`/schools/users/${u.id}/mfa/reset`);
      setUsers(prev => prev.map(x => x.id === u.id ? { ...x, mfa_enabled: false } : x));
    } catch {
      alert("שגיאה באיפוס אימות דו-שלבי. נסה שוב.");
    } finally {
      setResettingMfaUserId(null);
    }
  }

  function handleUserImport(e) {
    const file = e.target.files[0];
    if (!file) return;
    e.target.value = "";
    setUserImportResult(null);
    const reader = new FileReader();
    reader.onload = (ev) => {
      try {
        const wb = XLSX.read(ev.target.result, { type: "array" });
        const ws = wb.Sheets[wb.SheetNames[0]];
        const allRows = XLSX.utils.sheet_to_json(ws, { header: 1, defval: "" });
        const nonEmpty = allRows.filter(r => r.some(c => String(c).trim() !== ""));
        if (nonEmpty.length < 2) {
          setUserImportResult({ imported: 0, errors: ["הקובץ ריק או לא מכיל נתונים"] });
          return;
        }
        const headers = nonEmpty[0].map(h => String(h).trim());
        const previewRow = nonEmpty[1].map(v => String(v).trim());
        const dataRows = nonEmpty.slice(1);
        setUserImportMappingData({ headers, previewRow, dataRows });
      } catch {
        setUserImportResult({ imported: 0, errors: ["שגיאה בקריאת הקובץ — ודא שמדובר בקובץ Excel תקין"] });
      }
    };
    reader.readAsArrayBuffer(file);
  }

  async function confirmUserImport(mapping) {
    if (!userImportMappingData) return;
    setUserImportMappingData(null);
    setImportingUsers(true);
    setUserImportResult(null);
    const { dataRows } = userImportMappingData;
    let imported = 0;
    const errors = [];

    for (let i = 0; i < dataRows.length; i++) {
      const row = dataRows[i];
      setUserImportProgressMsg(`מזמין... ${i + 1} / ${dataRows.length}`);
      const email = String(row[mapping.email] ?? "").trim();
      const full_name = String(row[mapping.full_name] ?? "").trim();
      const role = mapping.role !== null
        ? normalizeRole(String(row[mapping.role] ?? "").trim())
        : "advisor";
      const work_phone = mapping.work_phone !== null
        ? String(row[mapping.work_phone] ?? "").replace(/\D/g, "").slice(0, 10)
        : "";

      if (!email || !full_name) {
        errors.push(`שורה ${i + 2}: חסר אימייל או שם מלא`);
        continue;
      }
      if (work_phone && !WORK_PHONE_REGEX.test(work_phone)) {
        errors.push(`שורה ${i + 2} (${email}): טלפון עבודה לא תקין — נדרשות 10 ספרות המתחילות ב-05`);
        continue;
      }
      try {
        await axios.post("/schools/users/invite", { email, full_name, role, work_phone });
        imported++;
      } catch (err) {
        const detail = err.response?.data?.detail || "שגיאה לא ידועה";
        errors.push(`שורה ${i + 2} (${email}): ${detail}`);
      }
    }

    setUserImportProgressMsg("");
    setImportingUsers(false);
    setUserImportResult({ imported, errors });
    if (imported > 0) await loadUsers();
  }

  // "הורדת תבנית": an empty workbook with only what the school has to supply — symbol first,
  // then the mapping window's fields in its reading order (פרטי בית הספר, אנשי קשר, פרטי ליווי,
  // הערות, מתאמי פגישות), WITHOUT the fields "השלם מהמאגר" fills from the directory. One column
  // per meeting coordinator (the backup priorities are optional). The user still maps the columns.
  function downloadSchoolImportTemplate() {
    const contactKeys = (suffix) => ["principal", "secretary", "finance_contact"]
      .flatMap(p => ["name", "phone", "email"].map(c => `${p}${suffix}_${c}`));
    const order = [
      "symbol",
      ...IMPORT_FIELD_CONFIG.filter(f => f.section === "school" && f.key !== "symbol").map(f => f.key),
      ...contactKeys(""), ...contactKeys("_chativa"),
      "service_type", "client_status",
      ...["gefen", "current", "district"].flatMap(t => [`advisor_${t}`, `meeting_allocation_${t}`, `meeting_duration_${t}`]),
      "general_notes",
      "coordinator_gefen", "coordinator_current", "coordinator_district",
      "coordinator_gefen_beinayim", "coordinator_gefen_tichon", "coordinator_current_beinayim", "coordinator_current_tichon",
    ];
    const SIX_YEAR_HEADERS = {
      coordinator_gefen_beinayim: "שש שנתי מתאם פגישות גפן-חטיבת ביניים",
      coordinator_gefen_tichon: "שש שנתי מתאם פגישות גפן-תיכון",
      coordinator_current_beinayim: "שש שנתי מתאם פגישות שוטף-חטיבת ביניים",
      coordinator_current_tichon: "שש שנתי מתאם פגישות שוטף-תיכון",
    };
    const byKey = Object.fromEntries(IMPORT_FIELD_CONFIG.map(f => [f.key, f]));
    const headers = order
      // The principal's name stays (decided 2026-12-22) — next to the principal's phone and email.
      .filter(k => byKey[k] && (!byKey[k].fromDirectory || k === "principal_name"))
      .map(k => SIX_YEAR_HEADERS[k] || byKey[k].label);
    const ws = XLSX.utils.aoa_to_sheet([headers]);
    ws["!cols"] = headers.map(h => ({ wch: Math.max(12, h.length + 2) }));
    const wb = XLSX.utils.book_new();
    wb.Workbook = { Views: [{ RTL: true }] };
    XLSX.utils.book_append_sheet(wb, ws, "בתי ספר");
    XLSX.writeFile(wb, "תבנית ייבוא בתי ספר.xlsx");
  }

  function handleImport(e) {
    const file = e.target.files[0];
    if (!file) return;
    e.target.value = "";
    setImportResult(null);
    const reader = new FileReader();
    reader.onload = (ev) => {
      try {
        const wb = XLSX.read(ev.target.result, { type: "array" });
        const ws = wb.Sheets[wb.SheetNames[0]];
        const allRows = XLSX.utils.sheet_to_json(ws, { header: 1, defval: "" });
        const nonEmpty = allRows.filter(r => r.some(c => String(c).trim() !== ""));
        if (nonEmpty.length < 2) {
          setImportResult({ imported: 0, errors: ["הקובץ ריק או לא מכיל נתונים"] });
          return;
        }
        const headers = nonEmpty[0].map(h => String(h).trim());
        const previewRow = nonEmpty[1].map(v => String(v).trim());
        const dataRows = nonEmpty.slice(1);
        setImportMappingData({ headers, previewRow, dataRows });
        // A fixed "יועץ מלווה" in the mapping window is picked from the org's users.
        if (!users || users.length === 0) {
          axios.get("/schools/users/all").then(res => { if (Array.isArray(res.data)) setUsers(res.data); }).catch(() => {});
        }
      } catch {
        setImportResult({ imported: 0, errors: ["שגיאה בקריאת הקובץ — ודא שמדובר בקובץ Excel תקין"] });
      }
    };
    reader.readAsArrayBuffer(file);
  }

  // Fields that don't belong on the SchoolIn payload (POST /schools/) — they're written
  // separately to school_year_admin_data / the typed advisor endpoints after creation.
  const IMPORT_YEAR_ADMIN_KEYS = ["service_type", "client_status"];
  const IMPORT_ADVISOR_KEYS = { advisor_gefen: "gefen", advisor_current: "current", advisor_district: "district" };

  const COORDINATOR_NAME_FIELD = {
    principal: "principal_name", principal_chativa: "principal_chativa_name",
    secretary: "secretary_name", secretary_chativa: "secretary_chativa_name",
    finance_contact: "finance_contact_name", finance_contact_chativa: "finance_contact_chativa_name",
  };

  // Closed-vocabulary columns and how to recognize / resolve them in the modal.
  const CLOSED_FIELD_SPECS = {
    stage:           { label: "חשבונות במערכת גפן", target: "school",    match: matchStage,       kind: "select", allowEmpty: true,  options: () => SCHOOL_STAGE_OPTIONS.filter(o => o.value) },
    district:        { label: "מחוז",      target: "school",    match: matchDistrict,    kind: "select", allowEmpty: true,  options: () => DISTRICT_OPTIONS.map(d => ({ value: d, label: d })) },
    sector:          { label: "מגזר",      target: "school",    match: matchSector,      kind: "select", allowEmpty: true,  options: () => SECTOR_OPTIONS.filter(o => o.value) },
    supervision:     { label: "פיקוח",     target: "school",    match: matchSupervision, kind: "select", allowEmpty: true,  options: () => SUPERVISION_OPTIONS.filter(o => o.value) },
    service_type:    { label: "סוג שירות", target: "yearAdmin", match: matchServiceType, kind: "select", allowEmpty: false, options: () => SERVICE_TYPE_OPTIONS },
    client_status:   { label: "סטטוס לקוח", target: "yearAdmin", match: matchClientStatus, kind: "select", allowEmpty: false, options: () => CLIENT_STATUS_OPTIONS },
    grade_levels:    { label: "שכבות לימוד", target: "school",  match: matchGradeLevels, kind: "chips",  options: () => GRADE_LEVEL_OPTIONS },
    study_days:      { label: "ימי לימוד", target: "school",    match: matchStudyDays,   kind: "chips",  options: () => STUDY_DAY_OPTIONS },
    meeting_allocation_gefen:    { label: "הקצאת פגישות [גפן]",  target: "yearAdmin", match: matchMeetingAllocation, kind: "number" },
    meeting_allocation_current:  { label: "הקצאת פגישות [שוטף]", target: "yearAdmin", match: matchMeetingAllocation, kind: "number" },
    meeting_allocation_district: { label: "הקצאת פגישות [מחוז]", target: "yearAdmin", match: matchMeetingAllocation, kind: "number" },
    meeting_duration_gefen:      { label: "זמן לפגישה [גפן]",   target: "yearAdmin", match: matchMeetingDuration,  kind: "duration" },
    meeting_duration_current:    { label: "זמן לפגישה [שוטף]",  target: "yearAdmin", match: matchMeetingDuration,  kind: "duration" },
    meeting_duration_district:   { label: "זמן לפגישה [מחוז]",  target: "yearAdmin", match: matchMeetingDuration,  kind: "duration" },
  };

  // The meeting-coordinator slots a row needs and the ones its cells resolve. `contactView` =
  // the contact names known for the row (the file, plus what the org's existing card has).
  // `fixedRoles` = "ערך קבוע" per slot (מתאם פגישות), used when the slot's cells are all empty.
  function resolveImportCoordinators(stage, serviceType, coordinatorRawBySlot, contactView, fixedRoles = {}) {
    const requiredSlots = slotsForSchool({ stage }, serviceType);
    const coordinators = {};
    const coordinatorProblems = [];
    for (const slot of requiredSlots) {
      const raw = coordinatorRawBySlot[slot] || "";
      const coordRes = raw ? resolveCoordinator(raw, contactView) : (fixedRoles[slot] ? { role: fixedRoles[slot] } : resolveCoordinator(raw, contactView));
      const role = coordRes?.role || null;
      const name = role ? (contactView[COORDINATOR_NAME_FIELD[role]] || "") : "";
      if (role && name) {
        coordinators[slot] = role;
      } else {
        coordinatorProblems.push({ slot, raw, suggestedRole: role || "", suggestedName: name });
      }
    }
    return { requiredSlots, coordinators, coordinatorProblems };
  }

  // Parse one mapped Excel row into a structured plan row (no network calls, no writes).
  // ctx.preview = POST /schools/import/preview by symbol; ctx.fillFromDirectory = "השלם מהמאגר".
  function parseImportRow(row, i, mapping, idx, existingBySymbol, ctx = {}) {
    const school = {};
    const yearAdmin = {};
    const advisorRaw = { gefen: "", current: "", district: "" };
    const rawByKey = {};
    const coordinatorRawBySlot = {};
    let generalNotes = "";
    let financeSoftwareRaw = "";
    let ministryStageRaw = "";
    // "ערך קבוע לכל בתי הספר": used where the row's cell is empty (or no column was mapped).
    // Already in the stored form — never goes through match(), and never replaces an unclear value.
    const fixed = ctx.fixed || {};
    const hasFixed = (k) => fixed[k] !== undefined && fixed[k] !== null && !(Array.isArray(fixed[k]) && fixed[k].length === 0);
    const fixedCoordinatorRoles = {};
    const fixedAdvisors = {};
    let fixedFinance;
    IMPORT_FIELD_CONFIG.forEach(f => {
      // coordinator_<slot>: up to 3 ranked columns each — take the first that is not
      // blank / an Excel error / a lone 0 (a broken lookup result).
      if (f.key.startsWith("coordinator_")) {
        const slot = f.key.slice("coordinator_".length);
        const cols = Array.isArray(mapping[f.key]) ? mapping[f.key] : [mapping[f.key]];
        for (const c of cols) {
          if (c === null || c === undefined) continue;
          const v = String(row[c] ?? "").trim();
          if (isBlankOrError(v) || /^0+(\.0+)?$/.test(v)) continue;
          coordinatorRawBySlot[slot] = v;
          break;
        }
        if (!coordinatorRawBySlot[slot] && hasFixed(f.key)) fixedCoordinatorRoles[slot] = fixed[f.key];
        return;
      }
      let raw = "";
      if (mapping[f.key] !== null && mapping[f.key] !== undefined) {
        raw = String(row[mapping[f.key]] ?? "").trim();
        if (isBlankOrError(raw)) raw = "";
      }
      if (!raw && hasFixed(f.key)) {
        const v = fixed[f.key];
        if (f.key === "finance_software") fixedFinance = v;
        else if (IMPORT_ADVISOR_KEYS[f.key]) fixedAdvisors[IMPORT_ADVISOR_KEYS[f.key]] = v;
        else if (CLOSED_FIELD_SPECS[f.key]) (CLOSED_FIELD_SPECS[f.key].target === "yearAdmin" ? yearAdmin : school)[f.key] = v;
        else school[f.key] = v; // ministry_stage / profile selects
        return;
      }
      if (mapping[f.key] === null || mapping[f.key] === undefined) return;
      if (f.key === "finance_software") { financeSoftwareRaw = raw; return; }
      if (f.key === "ministry_stage") { ministryStageRaw = raw; return; }
      if (PROFILE_SELECT_KEYS.includes(f.key)) {
        // Free text at heart like the ministry stage — unknown wording becomes "אחר" + the text.
        if (raw) Object.assign(school, matchProfileSelect(f.key, raw));
        return;
      }
      if (f.key === "founded_year") {
        if (!raw) return;
        const year = raw.replace(/\.0+$/, "");
        if (isValidFoundedYear(year)) school.founded_year = Number(year);
        else rawByKey.founded_year = raw; // resolve in the problems modal
        return;
      }
      if (f.key === "general_notes") { generalNotes = raw; return; }
      if (IMPORT_ADVISOR_KEYS[f.key]) { advisorRaw[IMPORT_ADVISOR_KEYS[f.key]] = raw; return; }
      if (CLOSED_FIELD_SPECS[f.key]) { rawByKey[f.key] = raw; return; }
      if (f.key === "student_count") {
        const n = parseInt(raw.replace(/\D/g, ""), 10);
        school[f.key] = Number.isFinite(n) ? n : null;
        if (raw && !Number.isFinite(n)) rawByKey[f.key] = raw; // has text but no digits → resolve in modal
        return;
      }
      if (f.key.includes("phone")) { school[f.key] = normalizeImportedPhone(raw); return; }
      school[f.key] = raw;
    });

    // Resolve every closed-vocabulary field; collect the ones we could not map.
    const fieldIssues = [];
    for (const [key, spec] of Object.entries(CLOSED_FIELD_SPECS)) {
      if (!(key in rawByKey)) continue;
      const res = spec.match(rawByKey[key]);
      const bucket = spec.target === "yearAdmin" ? yearAdmin : school;
      bucket[key] = res.value;
      if (res.status === "none") {
        fieldIssues.push({
          field: key, label: spec.label, target: spec.target, kind: spec.kind,
          allowEmpty: !!spec.allowEmpty, raw: rawByKey[key],
          options: spec.options ? spec.options() : undefined,
          recognized: res.value, unknown: res.unknown || [],
        });
      }
    }
    // A six-year school's per-division coordinator left empty falls back to the regular
    // גפן / שוטף one (the cells, else its fixed role) — most six-year schools have one coordinator.
    for (const base of ["gefen", "current"]) {
      for (const slot of [`${base}_tichon`, `${base}_beinayim`]) {
        if (coordinatorRawBySlot[slot] || fixedCoordinatorRoles[slot]) continue;
        if (coordinatorRawBySlot[base]) coordinatorRawBySlot[slot] = coordinatorRawBySlot[base];
        else if (fixedCoordinatorRoles[base]) fixedCoordinatorRoles[slot] = fixedCoordinatorRoles[base];
      }
    }

    // "השלם מהמאגר": a field the row leaves empty takes the directory's value — only for a
    // symbol the org has no card for yet (an org copy / existing school keeps what its card has).
    const dirInfo = ctx.preview?.[String(school.symbol || "").trim()] || null;
    const filledFromDirectory = [];
    if (ctx.fillFromDirectory && dirInfo?.match === "directory_only") {
      for (const [k, v] of Object.entries(dirInfo.directory || {})) {
        if (k === "symbol" || rawByKey[k] || (k === "ministry_stage" && ministryStageRaw)) continue;
        const cur = school[k];
        if (cur === undefined || cur === null || cur === "" || (Array.isArray(cur) && cur.length === 0)) {
          school[k] = v;
          filledFromDirectory.push(k);
        }
      }
    }

    // Ministry stage is free text at heart — never a problem; unknown wording becomes "אחר" + text.
    const ministry = matchMinistryStage(ministryStageRaw);
    if (ministry.ministry_stage) {
      school.ministry_stage = ministry.ministry_stage;
      if (ministry.ministry_stage_other_text) school.ministry_stage_other_text = ministry.ministry_stage_other_text;
    }
    // A one-level Ministry stage fills an empty "חשבונות במערכת גפן" — never on a row that
    // updates an existing school (it already has its own value).
    const suggested = stageSuggestionForMinistryStage(school.ministry_stage);
    if (suggested && !school.stage && !(school.symbol && existingBySymbol?.get(school.symbol))) school.stage = suggested;
    if ("student_count" in rawByKey) {
      fieldIssues.push({ field: "student_count", label: "מס' תלמידים", target: "school", kind: "number", raw: rawByKey.student_count });
    }
    if ("founded_year" in rawByKey) {
      fieldIssues.push({ field: "founded_year", label: "שנת ייסוד", target: "school", kind: "year", raw: rawByKey.founded_year });
    }

    // Presence of imported חט"ב contact data is the signal that this role is split for this
    // school (no separate "same person?" import column) — mirrors the school-card UI toggle.
    school.principal_same_person = !school.principal_chativa_name;
    school.secretary_same_person = !school.secretary_chativa_name;
    school.finance_same_person = !school.finance_contact_chativa_name;

    // A new client needs a service type — it decides which meeting coordinators the school needs.
    // An existing school being updated keeps its own when the cell is empty.
    const duplicateSymbol = school.symbol ? existingBySymbol?.get(school.symbol) : null;
    if (!yearAdmin.service_type && !duplicateSymbol && !fieldIssues.some(fi => fi.field === "service_type")) {
      const spec = CLOSED_FIELD_SPECS.service_type;
      fieldIssues.push({
        field: "service_type", label: spec.label, target: spec.target, kind: spec.kind,
        allowEmpty: false, raw: "", options: spec.options(), recognized: null, unknown: [], missing: true,
      });
    }

    // One coordinator per applicable slot (stage/service_type-dependent) instead of a single
    // school-wide value — mirrors the school-card checkbox grid and _slots_for_school on the
    // backend. Contact names the org's existing card already has count too.
    const contactView = { ...(dirInfo?.contacts || {}) };
    for (const [k, v] of Object.entries(school)) if (v) contactView[k] = v;
    const { requiredSlots, coordinators, coordinatorProblems } =
      resolveImportCoordinators(school.stage, yearAdmin.service_type, coordinatorRawBySlot, contactView, fixedCoordinatorRoles);

    const advisorBase = {};
    const advisorProblems = {};
    for (const t of ["gefen", "current", "district"]) {
      const r = !advisorRaw[t] && fixedAdvisors[t] ? { ids: [...fixedAdvisors[t]], problems: [] } : resolveAdvisorCell(advisorRaw[t], idx);
      advisorBase[t] = r.ids;
      advisorProblems[t] = r.problems.map(p => ({ ...p, type: t, typeLabel: SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t }));
    }
    const requiredTypes = yearAdmin.client_status === "active" ? activeServiceTypes(yearAdmin.service_type) : [];

    const financeSoftware = !financeSoftwareRaw && fixedFinance !== undefined ? { value: fixedFinance, status: "ok" } : matchFinanceSoftware(financeSoftwareRaw);
    school.finance_software = financeSoftware.value;

    // A symbol matching an existing school (active OR in the recycle bin) must never silently
    // create a duplicate — surfaced as a problem requiring an explicit "update the existing
    // school instead" confirmation (or row removal), mirroring the server-side 409 that
    // create_school() now raises for the exact same collision on any other creation path.
    // The org's directory copy of the symbol is not a duplicate: the import makes it the client.
    const useDirectoryCopy = dirInfo?.match === "org_copy";
    const knownName = school.name || dirInfo?.school_name || "";

    const problems = [];
    if (!knownName || !school.symbol) problems.push({ kind: "missing_identity" });
    if (duplicateSymbol) problems.push({ kind: "duplicate_symbol", existing: duplicateSymbol });
    for (const cp of coordinatorProblems) {
      problems.push({ kind: "coordinator_issue", slot: cp.slot, suggestedRole: cp.suggestedRole, suggestedName: cp.suggestedName, raw: cp.raw });
    }
    if (financeSoftware.status === "none") problems.push({ kind: "finance_software_issue", raw: financeSoftwareRaw });
    for (const fi of fieldIssues) problems.push({ kind: "field_issue", field: fi.field });
    for (const t of ["gefen", "current", "district"]) problems.push(...advisorProblems[t]);
    for (const t of requiredTypes) {
      if (advisorBase[t].length === 0 && advisorProblems[t].length === 0) {
        problems.push({ kind: "advisor_missing_required", type: t, typeLabel: SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t });
      }
    }

    return {
      rowIndex: i, excelRow: i + 2,
      school, yearAdmin, coordinatorRawBySlot, coordinators, requiredSlots, generalNotes,
      financeSoftwareRaw, financeSoftwareIssue: financeSoftware.status === "none",
      fieldIssues, advisorRaw, advisorBase, advisorProblems, requiredTypes, problems, duplicateSymbol,
      contactView, fixedCoordinatorRoles, useDirectoryCopy, fillFromDirectory: !!ctx.fillFromDirectory, filledFromDirectory,
      directoryMatch: dirInfo?.match || null,
      name: knownName, symbol: school.symbol || "",
    };
  }

  // The problems modal re-derives the coordinator slots when the user picks a service type /
  // accounts that the file didn't give.
  function importRowSlots(planRow, serviceType, stage) {
    const { requiredSlots, coordinators } =
      resolveImportCoordinators(stage, serviceType, planRow.coordinatorRawBySlot, planRow.contactView || planRow.school, planRow.fixedCoordinatorRoles);
    return { requiredSlots, coordinators };
  }

  // Build final straight from the parsed row (fast path — no problems to resolve).
  function baseFinal(planRow) {
    const meetingCoordinators = { ...planRow.coordinators };
    return {
      school: {
        ...planRow.school,
        meeting_coordinators: meetingCoordinators,
        meeting_coordinator: Object.values(meetingCoordinators).find(Boolean) || null,
      },
      yearAdmin: { ...planRow.yearAdmin },
      advisorIdsByType: {
        gefen: [...planRow.advisorBase.gefen],
        current: [...planRow.advisorBase.current],
        district: [...planRow.advisorBase.district],
      },
    };
  }

  async function confirmImport(mapping, opts = {}) {
    if (!importMappingData) return;
    const { dataRows } = importMappingData;
    setLastImportMapping({ data: importMappingData, mapping, fillFromDirectory: !!opts.fillFromDirectory, fixed: opts.fixed || {} });
    setImportMappingData(null);
    setImportResult(null);
    // What the org and the national directory already know about each symbol: an existing
    // client, the org's directory copy (the import turns it into the client — never a second
    // card), or a directory entry ("השלם מהמאגר" fills what the row leaves empty).
    let preview;
    setImporting(true);
    setImportProgressMsg("בודק סמלי מוסד מול מאגר בתי הספר...");
    try {
      const symbols = mapping.symbol == null ? [] : dataRows.map(r => String(r[mapping.symbol] ?? "").trim()).filter(Boolean);
      const res = await axios.post("/schools/import/preview", { symbols }, { retryable: true });
      preview = res.data?.symbols || {};
    } catch {
      setImportResult({ imported: 0, errors: ["בדיקת סמלי המוסד מול מאגר בתי הספר נכשלה — נסו שוב בעוד רגע"] });
      return;
    } finally {
      setImporting(false);
      setImportProgressMsg("");
    }
    // The org users list is loaded lazily (only on the משתמשים/billing tabs). The import
    // needs it to match advisor cells by name/email/phone — fetch it now if it's empty.
    let userList = users;
    if (!userList || userList.length === 0) {
      setImportProgressMsg("טוען משתמשים...");
      try {
        const res = await axios.get("/schools/users/all");
        userList = Array.isArray(res.data) ? res.data : [];
        setUsers(userList);
      } catch {
        userList = [];
      }
      setImportProgressMsg("");
    }
    const idx = buildUserMatchIndex(userList);
    // An existing client or a recycle-bin school of the symbol (from the server — never only
    // what this tab happens to have loaded).
    const existingBySymbol = new Map(
      Object.entries(preview)
        .filter(([, p]) => p.match === "client" || p.match === "recycle")
        .map(([sym, p]) => [sym, { id: p.school_id, name: p.school_name, status: p.match === "recycle" ? "pending_deletion" : "active" }])
    );
    const ctx = { preview, fillFromDirectory: !!opts.fillFromDirectory, fixed: opts.fixed || {} };
    const rows = dataRows.map((row, i) => parseImportRow(row, i, mapping, idx, existingBySymbol, ctx));
    // The same symbol in several rows of the file: only one card per symbol, so the user picks
    // which row to import (the problems modal removes the others).
    const rowsBySymbol = new Map();
    for (const r of rows) {
      if (!r.symbol) continue;
      if (!rowsBySymbol.has(r.symbol)) rowsBySymbol.set(r.symbol, []);
      rowsBySymbol.get(r.symbol).push(r);
    }
    for (const group of rowsBySymbol.values()) {
      if (group.length < 2) continue;
      const members = group.map(r => ({ rowIndex: r.rowIndex, excelRow: r.excelRow, name: r.name }));
      for (const r of group) {
        r.fileDuplicateRows = members;
        r.problems.push({ kind: "file_duplicate" });
      }
    }
    if (rows.some(r => r.problems.length > 0)) {
      setImportPlan({ rows });
      return;
    }
    commitSchoolImport(rows.map(r => ({ ...r, final: baseFinal(r) })));
  }

  // Write phase — shared by the fast path and the modal's "onCommit". Each row must
  // already carry `final` = { school, advisorIdsByType } — `school.meeting_coordinators` /
  // `meeting_coordinator` and any manually-resolved contact name fields are already fully
  // baked in by baseFinal() (fast path) or the problems modal's handleSubmit (resolved path).
  async function commitSchoolImport(resolvedRows) {
    setImportPlan(null);
    setImporting(true);
    setImportResult(null);
    let imported = 0;
    const errors = [];
    for (let n = 0; n < resolvedRows.length; n++) {
      const r = resolvedRows[n];
      setImportProgressMsg(`מייבא... ${n + 1} / ${resolvedRows.length}`);
      const school = { ...r.final.school };
      // Access default for imported schools: restricted to the assigned מלווים (owners/managers
      // always see everything regardless). Never leave it null — that means "open to all advisors".
      // An empty array is still "restricted" (advisor_schools rows grant the actual access).
      school.restrict_access_to = [...new Set([
        ...(r.final.advisorIdsByType?.gefen || []),
        ...(r.final.advisorIdsByType?.current || []),
        ...(r.final.advisorIdsByType?.district || []),
      ])];
      // An empty founded year (the problems modal's "leave empty") must never wipe the year an
      // existing school already has — the PUT clears a profile field when it is sent as null.
      if (school.founded_year == null) delete school.founded_year;
      const existingSchoolId = r.final.existingSchoolId;
      let yearAdminToSave = r.final.yearAdmin || r.yearAdmin || {};
      if (existingSchoolId) {
        // Updating an existing school: an empty cell never erases what the card already has.
        for (const [k, v] of Object.entries(school)) {
          if (isEmptyImportValue(v)) delete school[k];
        }
        for (const [flag, nameKey] of [["principal_same_person", "principal_chativa_name"], ["secretary_same_person", "secretary_chativa_name"], ["finance_same_person", "finance_contact_chativa_name"]]) {
          if (!school[nameKey]) delete school[flag];
        }
        if (!school.name) school.name = r.duplicateSymbol?.name || schools.find(s => s.id === existingSchoolId)?.name || "";
        yearAdminToSave = Object.fromEntries(Object.entries(yearAdminToSave).filter(([, v]) => !isEmptyImportValue(v)));
        // Access: the file's advisors are added to whoever already sees the school — never taken away.
        const current = schools.find(s => s.id === existingSchoolId);
        if (!current || current.restrict_access_to == null) delete school.restrict_access_to;
        else school.restrict_access_to = [...new Set([...(current.restrict_access_to || []), ...(school.restrict_access_to || [])])];
      } else {
        // Always: the server turns the org's directory copy into the client only when one exists —
        // also for a symbol typed in the problems modal, which the preview never saw.
        school.use_directory_copy = true;
        if (r.fillFromDirectory) school.fill_from_directory = true;
      }
      // Updating an existing (duplicate-symbol) school never needs coordinators re-supplied —
      // PUT only overwrites whatever fields this row actually provides.
      const missingCoordinatorSlots = (r.requiredSlots || []).some(slot => !school.meeting_coordinators?.[slot]);
      const hasName = school.name || r.useDirectoryCopy || (r.fillFromDirectory && r.directoryMatch === "directory_only");
      if (!existingSchoolId && (!hasName || !school.symbol || missingCoordinatorSlots)) {
        errors.push(`שורה ${r.excelRow}: חסרים פרטי חובה (שם / סמל / מתאם פגישות) — לא יובאה`);
        continue;
      }
      try {
        let newId;
        if (existingSchoolId) {
          await axios.put(`/schools/${existingSchoolId}`, school, surface("import"));
          newId = existingSchoolId;
        } else {
          const res = await axios.post("/schools/", school, surface("import"));
          newId = res.data.id;
        }
        imported++;
        const yearAdmin = yearAdminToSave;
        if (Object.values(yearAdmin).some(v => v !== null && v !== undefined && v !== "")) {
          try {
            await axios.put(`/schools/${newId}/year-admin-data`, yearAdmin, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("import") });
          } catch {
            errors.push(`שורה ${r.excelRow} (${school.name}): שמירת נתוני השנה (סוג שירות / סטטוס / הקצאות) נכשלה`);
          }
        }
        for (const t of ["gefen", "current", "district"]) {
          for (const advisorId of (r.final.advisorIdsByType[t] || [])) {
            try {
              await axios.post(`/schools/${newId}/advisors/${t}`, { advisor_id: advisorId }, surface("import"));
            } catch {
              const label = SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t;
              errors.push(`שורה ${r.excelRow} (${school.name}): שיוך יועץ ${label} נכשל`);
            }
          }
        }
        const notes = String(r.generalNotes || "").trim();
        if (notes) {
          try {
            await axios.post(`/schools/${newId}/notes`, { note_type: "general", content: notes, imported_from_excel: true });
          } catch {
            errors.push(`שורה ${r.excelRow} (${school.name}): שמירת ההערה הכללית נכשלה`);
          }
        }
      } catch (err) {
        const rawDetail = err.response?.data?.detail;
        const detail = typeof rawDetail === "string" ? rawDetail : (rawDetail?.message || "שגיאה לא ידועה");
        errors.push(`שורה ${r.excelRow} (${school.name}): ${detail}`);
      }
    }
    setImportProgressMsg("");
    setImporting(false);
    setImportResult({ imported, errors });
    if (imported > 0) await loadSchools();
  }

  const symbolError = validateSymbol(schoolForm.symbol);
  const schoolPhoneError = validateSchoolPhone(schoolForm.school_phone);

  // Compute the months to show in the billing tab (newest first = rightmost in RTL)
  const orgJoinDate = users.length > 0
    ? users.reduce((min, u) => {
        if (!u.created_at) return min;
        const d = new Date(u.created_at);
        return (!min || d < min) ? d : min;
      }, null)
    : null;
  const billingMonths = (() => {
    const today = new Date();
    const result = [];
    for (let i = 0; i < 6; i++) {
      const d = new Date(today.getFullYear(), today.getMonth() - i, 1);
      if (orgJoinDate) {
        const orgStart = new Date(orgJoinDate.getFullYear(), orgJoinDate.getMonth(), 1);
        if (d < orgStart) break;
      }
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
      result.push({ key, year: d.getFullYear(), month: d.getMonth(), label: `${HEBREW_MONTHS[d.getMonth()]} ${d.getFullYear()}` });
    }
    return result;
  })();
  const activeBillingMonth = billingMonthTab && billingMonths.some(m => m.key === billingMonthTab)
    ? billingMonthTab
    : (billingMonths[0]?.key ?? null);

  const showBillingTab = myRole === "owner" || (myRole === "manager" && permDefaults?.can_view_billing?.manager === true);
  const showSettingsTab = myRole === "owner" || (myRole === "manager" && canViewOrgSettings);
  const showIntegrationsTab = myRole === "owner" || myRole === "manager";
  const showAttendanceTab = myRole === "owner" || myRole === "manager";
  const showCallsTab = myRole === "owner" || myRole === "manager";
  const showPerformanceTab = myRole === "owner" || myRole === "manager";
  const showCollectionTab = myRole === "owner" || myRole === "manager";
  const AGENT_WIDGET_ENABLED = false; // temporarily hidden from frontend while under improvement — flip to true to restore
  const showAgentWidget = AGENT_WIDGET_ENABLED && (myRole === "owner" || myRole === "manager");
  // null=loading, true=allowed, false=denied
  // owner → always true; manager → depends on permDefaults (null while loading → treat as not-yet-known)
  const canAddSchool = myRole === "owner"
    ? true
    : myRole === "manager" && permDefaults !== null
      ? permDefaults?.can_add_school?.manager !== false
      : null;

  const canChangeRole = myRole === "owner"
    ? true
    : myRole === "manager" && permDefaults !== null
      ? permDefaults?.can_change_user_role?.manager === true
      : null;

  // Derived rows for the new admin schools table (active schools only — "סל מחזור" below it
  // is unaffected and keeps reading straight from `schools`).
  // The whole pipeline below is memoized: at 550+ schools it used to recompute (every row's
  // labels / dates / control-letter reduce) on every render — every keystroke, autosave, or
  // popover toggle — which froze the tab.
  const activeAdminSchools = useMemo(
    () => schools.filter(s => s.status === "active" || !s.status),
    [schools],
  );
  const filteredAdminSchools = useMemo(() => {
    const q = debouncedAdminSearch.trim();
    if (!q) return activeAdminSchools;
    return activeAdminSchools.filter(s =>
      (s.name || "").includes(q) || (s.symbol || "").includes(q) || (s.city || "").includes(q),
    );
  }, [activeAdminSchools, debouncedAdminSearch]);
  // Rows for the header sort/filter (ColumnHeaderFilter, as on the home screen) — searched
  // schools only, so a column's value list matches what the search left.
  const adminFilterRows = useMemo(
    () => filteredAdminSchools.map(s => ({
      school: s,
      filterValues: adminFilterValues(s, yearAdminData[s.id] || EMPTY_OBJ, quarterlyNotesSummary[s.id]),
    })),
    [filteredAdminSchools, yearAdminData, quarterlyNotesSummary],
  );
  const sortedAdminSchools = useMemo(() => {
    let rows = adminFilterRows;
    if (Object.keys(adminColumnFilters).length > 0) {
      rows = rows.filter(r => passesAllColumnFilters(r, adminColumnFilters, ADMIN_FILTER_META));
    }
    if (adminSortSpecs.length > 0) rows = [...rows].sort(buildRowComparator(adminSortSpecs, ADMIN_FILTER_META));
    return rows.map(r => r.school);
  }, [adminFilterRows, adminColumnFilters, adminSortSpecs]);
  const adminColumnFilterActiveKeys = useMemo(() => Object.keys(adminColumnFilters), [adminColumnFilters]);
  // Each filtered column's full value list — lets the active-filters bar say "הכל חוץ מ: X".
  const adminFilterValueOptions = useMemo(() => {
    const out = {};
    for (const key of adminColumnFilterActiveKeys) {
      const vals = new Set();
      for (const r of adminFilterRows) {
        const v = r.filterValues[key];
        for (const x of Array.isArray(v) ? (v.length ? v : [null]) : [v]) {
          vals.add(x === null || x === undefined || x === "" ? "__BLANK__" : String(x));
        }
      }
      out[key] = [...vals];
    }
    return out;
  }, [adminColumnFilterActiveKeys, adminFilterRows]);
  // "סוכן ניהול" still speaks the old filter/sort shape — see adminFiltersFromAgent.
  const setAdminFiltersFromAgent = useCallback(f => setAdminColumnFilters(adminFiltersFromAgent(f)), []);
  const setAdminSortKeyFromAgent = useCallback(key => setAdminSortSpecs(key ? [{ key, dir: "asc" }] : []), []);
  const setAdminSortDirFromAgent = useCallback(dir => setAdminSortSpecs(prev => (prev.length ? [{ ...prev[0], dir }] : prev)), []);
  const visibleAdminColOrder = useMemo(
    () => adminColOrder.filter(k => adminColVisible[k] && ADMIN_ALL_COLUMNS.some(c => c.key === k)),
    [adminColOrder, adminColVisible],
  );
  const adminColumnCategories = useMemo(() => [
    { title: "כללי", cols: ADMIN_IDENTITY_COLUMNS },
    { title: "הקצאות", cols: ADMIN_ALLOCATION_COLUMNS },
    { title: "פגישות שבוצעו", cols: ADMIN_MEETINGS_DONE_COLUMNS },
    { title: "ניהולי", cols: ADMIN_DATA_COLUMNS },
    { title: "מכתב בקרה", cols: ADMIN_CONTROL_LETTER_COLUMNS },
    { title: "אנשי קשר", cols: ADMIN_CONTACT_COLUMNS },
  ], []);

  // Stable handler bag for <SchoolRow> — always calls the latest closures (via ref) so the
  // object identity never changes and React.memo on the row stays effective.
  const rowFnRef = useRef({});
  rowFnRef.current = {
    onSaveFieldBulkAware, downloadContractFile, openContractUpload,
    downloadControlLetterFile, createQuarterlyNote, saveQuarterlyNoteEdit, setShowSchoolNotesModalFor,
    onSaveSchoolFieldBulkAware, onAdvisorSearchChangeBulkAware, onAdvisorPendingBulkAware, toggleBulkCell, loadUsers, openMeetingPlan,
  };
  const rowHandlers = useMemo(() => ({
    onSaveField: (...a) => rowFnRef.current.onSaveFieldBulkAware(...a),
    onDownloadContractFile: (...a) => rowFnRef.current.downloadContractFile(...a),
    onOpenContractUpload: (...a) => rowFnRef.current.openContractUpload(...a),
    onDownloadControlLetterFile: (...a) => rowFnRef.current.downloadControlLetterFile(...a),
    onCreateQuarterlyNote: (...a) => rowFnRef.current.createQuarterlyNote(...a),
    onSaveQuarterlyNoteEdit: (...a) => rowFnRef.current.saveQuarterlyNoteEdit(...a),
    onOpenNotesModal: (...a) => rowFnRef.current.setShowSchoolNotesModalFor(...a),
    onSaveSchoolField: (...a) => rowFnRef.current.onSaveSchoolFieldBulkAware(...a),
    onAdvisorSearchChange: (...a) => rowFnRef.current.onAdvisorSearchChangeBulkAware(...a),
    onAdvisorPending: (...a) => rowFnRef.current.onAdvisorPendingBulkAware(...a),
    onToggleBulkCell: (...a) => rowFnRef.current.toggleBulkCell(...a),
    onRetryLoadUsers: (...a) => rowFnRef.current.loadUsers(...a),
    onOpenMeetingPlan: (...a) => rowFnRef.current.openMeetingPlan(...a),
  }), []);

  // Row virtualization for the admin schools table — only ~40 <SchoolRow>s are mounted at a
  // time regardless of how many schools the org has, so the tab opens instantly and scrolls
  // smoothly at any scale.
  //
  // Each row's height is measured ONCE and then frozen (until the table's data/columns change).
  // Why: the table uses auto layout, so column widths depend on which rows are mounted.
  // Re-measuring on every resize closed a loop — mounting/unmounting a row at the range's edge
  // changed the widths, which wrapped text and changed the other rows' heights, which moved the
  // range's edge back — and the whole table flickered nonstop (2026-11-30, at the top of the
  // table). A frozen height only affects the spacer rows' accuracy, never the real rows.
  const adminTableScrollRef = useRef(null);
  const adminRowHeightsRef = useRef(new Map());
  const adminRowVirtualizer = useVirtualizer({
    count: sortedAdminSchools.length,
    getScrollElement: () => adminTableScrollRef.current,
    estimateSize: () => 49,
    overscan: 12,
    getItemKey: useCallback(i => sortedAdminSchools[i]?.id ?? i, [sortedAdminSchools]),
    measureElement: useCallback((el) => {
      const key = el.getAttribute("data-row-key");
      const cached = adminRowHeightsRef.current.get(key);
      if (cached) return cached;
      const h = Math.round(el.getBoundingClientRect().height);
      if (h > 0) adminRowHeightsRef.current.set(key, h);
      return h;
    }, []),
  });
  // Real content/layout changes: forget the frozen heights and re-measure the mounted rows.
  useLayoutEffect(() => {
    adminRowHeightsRef.current.clear();
    adminRowVirtualizer.elementsCache?.forEach(node => {
      if (node.isConnected) adminRowVirtualizer.measureElement(node);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sortedAdminSchools, yearAdminData, quarterlyNotesSummary, visibleAdminColOrder, bulkEditMode, users, editingAdminNotesKey]);

  const tabs = [
    { id: "schools", label: "בתי ספר" },
    { id: "users", label: "משתמשים" },
    { id: "tasks", label: "משימות" },
    { id: "meetings", label: "פגישות" },
    ...(showCallsTab ? [{ id: "calls", label: "שיחות" }] : []),
    ...(showPerformanceTab ? [{ id: "performance", label: "ביצועים" }] : []),
    { id: "connections", label: "חיבורים" },
    ...(showAttendanceTab ? [{ id: "attendance", label: "שעון נוכחות" }] : []),
    ...(showCollectionTab ? [{ id: "collection", label: "גבייה" }] : []),
    { id: "permissions", label: "הרשאות" },
    ...(showIntegrationsTab ? [{ id: "integrations", label: "אינטגרציות" }] : []),
    ...(showBillingTab ? [{ id: "billing", label: "חיובים" }] : []),
    ...(showSettingsTab ? [{ id: "settings", label: "הגדרות" }] : []),
  ];

  // Keeps the "פאנל ניהול" title's right edge exactly above the first (rightmost) tab,
  // even though the tab row itself is centered as a group — its start position shifts with
  // the tab count, viewport width, and the sidebar's own width, so this measures the real
  // rendered gap directly instead of trying to predict it in CSS. ResizeObserver (not a
  // window "resize" listener) so it also reacts to the sidebar collapsing/expanding, which
  // changes this container's width without the window itself resizing.
  const tabsHeaderRef = useRef(null);
  const firstTabRef = useRef(null);
  const [titleInset, setTitleInset] = useState(0);
  useLayoutEffect(() => {
    const container = tabsHeaderRef.current;
    if (!container || !firstTabRef.current) return;
    function measure() {
      if (!container || !firstTabRef.current) return;
      const containerRect = container.getBoundingClientRect();
      const tabRect = firstTabRef.current.getBoundingClientRect();
      setTitleInset(Math.max(0, containerRect.right - tabRect.right));
    }
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(container);
    return () => ro.disconnect();
  }, [tabs.length]);

  return (
    <div dir="rtl" className="bg-scene min-h-screen">
      <Sidebar dark />

      <div style={{ marginRight: "var(--sidebar-w, 240px)", transition: "margin-right 0.25s cubic-bezier(0.4,0,0.2,1)" }}>
        {/* Header + tabs — always at a fixed width, independent of how wide the active
            tab's own content area needs to be, so the tab bar never shifts position.
            max-w-[100rem] (not max-w-4xl) so the row has room to fit without spilling past
            the box asymmetrically — RTL flex fills right-to-left, so once the row is wider
            than its container it overflows past the LEFT edge only, breaking the symmetric
            margins around the sidebar. flex-wrap (not overflow-x-auto — an RTL scroll
            container's scrollLeft:0 anchor is inconsistent across browsers, which just
            moved the asymmetry to the other side instead of fixing it) makes the row wrap
            onto a second line if it's ever too wide for the viewport, so every tab stays
            visible. The tab row is centered as a group (justify-center); the title's
            marginRight is measured live (titleInset, via ResizeObserver above) against the
            first tab's actual rendered position, so "פ" of "פאנל ניהול" always lands exactly
            above "ב" of "בתי ספר" — a CSS-only fit-content approach couldn't reliably
            reproduce a centered flex-wrap row's own intrinsic width across browsers. */}
        <div ref={tabsHeaderRef} className="mx-auto max-w-[100rem] px-6 pt-10">
          <h1
            className="text-2xl font-bold text-slate-900 mb-8"
            style={{ marginRight: titleInset }}
          >
            פאנל ניהול
          </h1>

          {/* Tabs */}
          <div className="flex flex-wrap justify-center items-end border-b border-slate-200 mb-6 gap-1">
            {tabs.map((t, i) => (
              <button
                key={t.id}
                ref={i === 0 ? firstTabRef : null}
                onClick={() => changeTab(t.id)}
                className={`px-4 py-2.5 text-sm font-medium transition-all border-b-2 -mb-px whitespace-nowrap ${
                  activeTab === t.id
                    ? "border-blue-600 text-blue-600 font-semibold"
                    : "border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        <div className={`mx-auto px-6 pb-10 ${
          activeTab === "users" ? "max-w-[95rem]" :
          activeTab === "meetings" ? "max-w-none" :
          ["schools", "calls", "performance", "collection", "tasks", "attendance"].includes(activeTab) ? "max-w-[100rem]" : "max-w-4xl"
        }`}>
          {/* Schools Tab */}
          {activeTab === "schools" && (
            <div>
              <div className="flex justify-end gap-2 mb-4" ref={adminColToolbarRef}>
                <div className="relative" ref={adminColPickerRef}>
                  <button type="button" onClick={() => { setShowAdminColPicker(o => !o); setAdminColPickerQuery(""); }} className="btn-ghost text-sm px-4 py-2"
                    aria-haspopup="true" aria-expanded={showAdminColPicker}>
                    עמודות לתצוגה
                  </button>
                  {showAdminColPicker && adminColPickerPos && createPortal(
                    <div
                      ref={adminColPickerMenuRef}
                      className="fixed z-50 bg-white border border-slate-200 rounded-xl py-2 shadow-lg"
                      style={{ top: adminColPickerPos.top, right: adminColPickerPos.right, minWidth: 820, maxWidth: "95vw" }}
                      dir="rtl"
                    >
                      <div className="px-3 pb-2">
                        <input
                          type="search"
                          autoFocus
                          value={adminColPickerQuery}
                          onChange={e => setAdminColPickerQuery(e.target.value)}
                          placeholder="חיפוש עמודה..."
                          className="w-full text-sm border border-slate-200 rounded-lg px-3 py-1.5 outline-none focus:border-blue-400 bg-white"
                          aria-label="חיפוש עמודה"
                        />
                      </div>
                      <div className="px-2 max-h-[70vh] overflow-y-auto">
                        {adminColumnCategories.map((cat, ci) => {
                          const matches = cat.cols.filter(col =>
                            !adminColPickerQuery.trim() || col.label.includes(adminColPickerQuery.trim())
                          );
                          if (matches.length === 0) return null;
                          return (
                            <div key={cat.title} className={ci === 0 ? "mb-2" : "mb-2 mt-5"}>
                              <p className="text-xs font-semibold text-black px-2 pt-2 pb-1 text-center">{cat.title}</p>
                              <div className="grid grid-cols-3 gap-x-6 gap-y-0.5">
                                {matches.map(col => (
                                  <label key={col.key} className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-slate-50 cursor-pointer">
                                    <input
                                      type="checkbox"
                                      checked={!!adminColVisible[col.key]}
                                      onChange={() => toggleAdminColVisible(col.key)}
                                      className="w-3.5 h-3.5 rounded accent-blue-600 flex-shrink-0"
                                    />
                                    <span className="text-sm text-slate-700 whitespace-nowrap">{col.label}</span>
                                  </label>
                                ))}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                      {adminColumnCategories.every(cat =>
                        cat.cols.filter(col => !adminColPickerQuery.trim() || col.label.includes(adminColPickerQuery.trim())).length === 0
                      ) && (
                        <p className="text-xs text-slate-400 px-4 py-2">לא נמצאו עמודות</p>
                      )}
                    </div>,
                    document.body
                  )}
                </div>
                <button type="button" onClick={() => setBulkEditMode(o => !o)}
                  aria-pressed={bulkEditMode}
                  className={`text-sm px-4 py-2 rounded-lg border transition-colors ${
                    bulkEditMode ? "bg-blue-600 border-blue-600 text-white" : "btn-ghost"
                  }`}>
                  עריכה מרובה{bulkEditMode && bulkSelection.schoolIds.size > 0 ? ` (${bulkSelection.schoolIds.size} נבחרו)` : ""}
                </button>
                {/* Opened by "ייבוא מאקסל" in the add-school window. */}
                <input ref={importRef} type="file" accept=".xlsx,.xls" className="hidden" onChange={handleImport} aria-label="ייבוא בתי ספר מאקסל" />
                <div className="relative group">
                  <button
                    onClick={canAddSchool === true && !importing ? () => setAddMethodOpen(true) : undefined}
                    disabled={canAddSchool !== true || importing}
                    className={`btn-blue text-sm px-4 py-2 ${canAddSchool !== true ? "opacity-40 cursor-not-allowed" : ""}`}
                  >{importing ? (importProgressMsg || "מייבא...") : "+ הוסף בית ספר"}</button>
                  {canAddSchool === false && (
                    <div className="absolute left-1/2 -translate-x-1/2 top-full mt-1.5 z-50 hidden group-hover:block w-max max-w-xs bg-yellow-50 border border-yellow-300 text-yellow-800 text-xs rounded-lg px-3 py-2 shadow-md whitespace-nowrap">
                      יש לבקש הרשאה מהבעלים כדי להוסיף בית ספר
                    </div>
                  )}
                </div>
              </div>

              {meetingPlanEdit && (() => {
                const firstYad = yearAdminData[meetingPlanEdit.schoolIds[0]] || {};
                const firstName = schools.find(s => s.id === meetingPlanEdit.schoolIds[0])?.name;
                return (
                  <MeetingPlanModal
                    types={["gefen", "current", "district"]}
                    askSeparate={meetingPlanEdit.bulk || firstYad.service_type === "gefen_current"
                      || !!firstYad.meeting_plan?.[SEPARATE_KEY]}
                    plan={meetingPlanEdit.bulk ? null : firstYad.meeting_plan}
                    allocations={meetingPlanEdit.bulk ? {} : {
                      gefen: firstYad.meeting_allocation_gefen, current: firstYad.meeting_allocation_current,
                      district: firstYad.meeting_allocation_district,
                    }}
                    bulk={meetingPlanEdit.bulk}
                    title={meetingPlanEdit.bulk ? `תוכנית עבודה — ${meetingPlanEdit.schoolIds.length} בתי ספר` : `תוכנית עבודה — ${firstName || ""}`}
                    academicYear={adminAcademicYear}
                    saving={meetingPlanSaving}
                    error={meetingPlanError}
                    onSave={saveMeetingPlanEdit}
                    onClose={() => setMeetingPlanEdit(null)}
                  />
                );
              })()}

              {/* Bulk-edit confirmation + undo — fixed-position so they stay visible
                  regardless of scroll position in the (potentially long/virtualized) table. */}
              {bulkConfirm && (
                <div role="alertdialog" aria-modal="true" aria-labelledby="bulk-confirm-text"
                  className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 bg-white border border-slate-200 rounded-xl shadow-lg px-5 py-3 flex items-center gap-3">
                  <span id="bulk-confirm-text" className="text-sm text-slate-800">{bulkConfirmMessage(bulkConfirm)}</span>
                  <button type="button" onClick={applyBulkConfirm} disabled={bulkApplying} className="btn-blue text-xs px-3 py-1.5">
                    {bulkApplying ? "מחיל..." : "כן, החל"}
                  </button>
                  <button type="button" onClick={() => setBulkConfirm(null)} className="btn-ghost text-xs px-3 py-1.5">ביטול</button>
                </div>
              )}
              {advisorGapNotice && (
                <div role="alert" className="fixed bottom-20 left-1/2 -translate-x-1/2 z-50 max-w-xl bg-amber-50 border border-amber-300 text-amber-900 rounded-xl shadow-lg px-5 py-3 flex items-start gap-3">
                  <span className="text-sm">{advisorGapNotice}</span>
                  <button type="button" onClick={() => setAdvisorGapNotice("")} aria-label="סגור הודעה" className="text-amber-700 hover:text-amber-900">✕</button>
                </div>
              )}
              {!bulkConfirm && bulkUndo?.message && (
                <div role="status" className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 bg-slate-900 text-white rounded-xl shadow-lg px-5 py-3 flex items-center gap-3">
                  <span className="text-sm">{bulkUndo.message}</span>
                  <button type="button" onClick={undoBulkAction} className="text-xs font-semibold text-blue-300 hover:text-blue-200 underline">בטל</button>
                  <button type="button" onClick={() => setBulkUndo(null)} aria-label="סגור הודעה" className="text-slate-400 hover:text-white">✕</button>
                </div>
              )}

              {importResult && (
                <div className={`glass-card rounded-xl p-4 mb-4 border ${importResult.errors.length > 0 ? "border-orange-200" : "border-green-200"}`}>
                  <p className="font-medium text-slate-800 text-sm">
                    {importResult.imported > 0 ? `ייובאו ${importResult.imported} בתי ספר בהצלחה` : "לא יובאו בתי ספר"}
                    {importResult.errors.length > 0 && ` · ${importResult.errors.length} שגיאות`}
                  </p>
                  {importResult.errors.map((e, i) => <p key={i} className="text-red-500 text-xs mt-1">{e}</p>)}
                </div>
              )}


              {/* School form */}
              {addMethodOpen && (
                <AddSchoolMethodChooser
                  onClose={() => setAddMethodOpen(false)}
                  onFromDirectory={() => { setAddMethodOpen(false); setAddChooserOpen(true); }}
                  onManual={() => { setAddMethodOpen(false); navigate("/school/new", { state: { backTo: `${location.pathname}?tab=schools` } }); }}
                  onImport={() => {
                    setAddMethodOpen(false);
                    const input = importRef.current;
                    if (!input) return;
                    // Closing the file picker without a file brings the add-school window back.
                    input.addEventListener("cancel", () => setAddMethodOpen(true), { once: true });
                    input.click();
                  }}
                  onDownloadTemplate={downloadSchoolImportTemplate}
                />
              )}
              {addChooserOpen && (
                <AddSchoolChooserModal schools={schools}
                  onClose={() => setAddChooserOpen(false)}
                  onBack={() => { setAddChooserOpen(false); setAddMethodOpen(true); }}
                  onManualAdd={() => { setAddChooserOpen(false); navigate("/school/new", { state: { backTo: `${location.pathname}?tab=schools` } }); }} />
              )}
              {showSchoolForm && (
                <div className="bg-white rounded-2xl border border-slate-200/60 shadow-sm p-6 mb-4">
                  <div className={SECTION_HEADER_CLS}>
                    {sectionTitle(Building2, editingSchool ? "עריכת פרטי בית הספר" : "הוספת בית ספר חדש", "bg-blue-50 text-blue-600")}
                    {editingSchool && canDeleteSchool && (
                      <div className="relative" ref={schoolFormDotsRef}>
                        <button
                          type="button"
                          onClick={() => setShowSchoolFormDots(o => !o)}
                          className="p-1.5 rounded-lg hover:bg-slate-100 transition-colors text-slate-400"
                          aria-label="אפשרויות נוספות"
                          aria-expanded={showSchoolFormDots}
                        >
                          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                            <circle cx="12" cy="5" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="12" cy="19" r="1.5"/>
                          </svg>
                        </button>
                        {showSchoolFormDots && (
                          <div className="absolute left-0 top-full mt-1 z-20 bg-white rounded-xl py-1 shadow-lg border border-slate-100" style={{ minWidth: 150 }} dir="rtl">
                            <button
                              type="button"
                              onClick={() => { setShowDeleteConfirm(true); setShowSchoolFormDots(false); }}
                              className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-red-500 hover:bg-red-50 text-right transition-colors"
                            >
                              מחק בית ספר
                            </button>
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* 3×3 tile grid — same visual language as SchoolPage.jsx's פרטי מוסד */}
                  <div className="grid grid-cols-3 gap-3">
                    <div className={TILE_CLS}>
                      <label htmlFor="school-name" className={TILE_LABEL_CLS}>שם מוסד</label>
                      <input id="school-name" className={`input-field ${triedSave && !schoolForm.name ? "border-red-400" : ""}`}
                        autoComplete="off" value={schoolForm.name}
                        onChange={e => setSchoolForm(p => ({ ...p, name: e.target.value }))} />
                      {triedSave && !schoolForm.name && <span className="text-xs text-red-500 block mt-0.5" role="alert">שדה חובה</span>}
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-city" className={TILE_LABEL_CLS}>עיר</label>
                      <input id="school-city" className="input-field" autoComplete="off" value={schoolForm.city}
                        onChange={e => setSchoolForm(p => ({ ...p, city: e.target.value }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-finance-software" className={TILE_LABEL_CLS}>תוכנת כספים</label>
                      <select id="school-finance-software" className="input-field text-sm"
                        value={schoolForm.finance_software}
                        onChange={e => {
                          const v = e.target.value;
                          // "" not null: update_school drops None values, so null would never clear it.
                          setSchoolForm(p => ({ ...p, finance_software: v, ...(v !== "other" && { finance_software_other_text: "" }) }));
                        }}>
                        {FINANCE_SOFTWARE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                      {schoolForm.finance_software === "other" && (
                        <input
                          type="text"
                          aria-label="תוכנת כספים - אחר, פירוט"
                          placeholder="פירוט (לא חובה)"
                          className="input-field text-sm mt-1"
                          autoComplete="off"
                          value={schoolForm.finance_software_other_text}
                          onChange={e => setSchoolForm(p => ({ ...p, finance_software_other_text: e.target.value }))}
                        />
                      )}
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-symbol" className={TILE_LABEL_CLS}>סמל מוסד</label>
                      <input id="school-symbol" className={`input-field ${(triedSave && symbolError) ? "border-red-400" : ""}`}
                        autoComplete="off" value={schoolForm.symbol}
                        onChange={e => setSchoolForm(p => ({ ...p, symbol: e.target.value.replace(/\D/g, "").slice(0, 6) }))}
                        dir="ltr" inputMode="numeric" maxLength={6} />
                      {schoolForm.symbol.length > 0 && symbolError && <span className="text-xs text-red-500 block mt-0.5" role="alert">{symbolError}</span>}
                      {triedSave && !schoolForm.symbol && <span className="text-xs text-red-500 block mt-0.5" role="alert">שדה חובה</span>}
                      {!editingSchool && triedSave && schoolForm.symbol && !symbolError && schools.some(s => s.symbol === schoolForm.symbol) && (
                        <span className="text-xs text-red-500 block mt-0.5" role="alert">סמל זה כבר קיים בארגון</span>
                      )}
                      {phoneDupPrompt && (
                        <DuplicateContactPhonesModal
                          groups={phoneDupPrompt}
                          onCancel={() => setPhoneDupPrompt(null)}
                          onConfirm={() => {
                            phoneDupConfirmedRef.current = duplicatePhonesKey(phoneDupPrompt);
                            setPhoneDupPrompt(null);
                            saveSchool();
                          }}
                        />
                      )}
                      {separatePrompt && (
                        <GefenCurrentCoordinatorsPrompt
                          onClose={() => setSeparatePrompt(false)}
                          onSeparate={() => {
                            setSeparatePrompt(false);
                            separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                            saveSchool({ markSeparate: true });
                          }}
                          onCombined={() => {
                            setSeparatePrompt(false);
                            separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                            saveSchool();
                          }}
                          onOpenPlan={() => {
                            setSeparatePrompt(false);
                            separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                            setFormPlanType("gefen");
                          }}
                        />
                      )}
                      {accountsRemovalPrompt && (
                        <GefenAccountsRemovalModal
                          mode="confirm"
                          academicYear={DEFAULT_ACADEMIC_YEAR}
                          removed={accountsRemovalPrompt.removed}
                          onCancel={() => setAccountsRemovalPrompt(null)}
                          onConfirm={() => { setAccountsRemovalPrompt(null); saveSchool({ confirmRemoval: true }); }}
                        />
                      )}
                      {!editingSchool && !schoolConflict && <DirectorySymbolHint symbol={schoolForm.symbol} />}
                      {schoolConflict && (
                        <div role="alert" className="text-xs text-red-600 mt-1 flex items-center gap-2 flex-wrap">
                          <span>
                            בית ספר עם סמל זה כבר קיים — <b>{schoolConflict.existing_school_name}</b>
                            {schoolConflict.existing_school_status === "pending_deletion" ? " (בסל מחזור)" : schoolConflict.existing_school_status === "directory" ? " (פתחו אותו בעבר ממאגר בתי הספר — בכרטיס שלו אפשר להוסיף אותו לרשימת הלקוחות)" : ""}
                          </span>
                          <button type="button" onClick={() => navigate(`/school/${schoolConflict.existing_school_id}${schoolConflict.existing_school_status === "directory" ? "?onboard=1" : ""}`)}
                            className="underline font-medium hover:text-red-700">
                            מעבר לכרטיס בית הספר
                          </button>
                        </div>
                      )}
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-authority" className={TILE_LABEL_CLS}>בעלות</label>
                      <input id="school-authority" className="input-field" autoComplete="off" value={schoolForm.authority}
                        onChange={e => setSchoolForm(p => ({ ...p, authority: e.target.value }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-phone" className={TILE_LABEL_CLS}>טלפון בית הספר</label>
                      <input id="school-phone"
                        className={`input-field ${schoolForm.school_phone && schoolPhoneError ? "border-red-400" : ""}`}
                        autoComplete="off" value={schoolForm.school_phone}
                        onChange={e => setSchoolForm(p => ({ ...p, school_phone: e.target.value.replace(/\D/g, "").slice(0, 10) }))}
                        dir="ltr" inputMode="numeric" />
                      {schoolForm.school_phone && schoolPhoneError && (
                        <span className="text-xs text-red-500 block mt-0.5" role="alert">{schoolPhoneError}</span>
                      )}
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-ministry-stage" className={TILE_LABEL_CLS}>שלב חינוך</label>
                      <select id="school-ministry-stage" className="input-field text-sm"
                        value={schoolForm.ministry_stage || ""}
                        onChange={e => {
                          const v = e.target.value;
                          setSchoolForm(p => ({ ...p, ministry_stage: v, ...(v !== MINISTRY_STAGE_OTHER && { ministry_stage_other_text: "" }) }));
                          // New school only: a one-level Ministry stage pre-fills an unset check split.
                          const suggested = stageSuggestionForMinistryStage(v);
                          if (!editingSchool && suggested && accountsDraft.length === 0) setAccountsDraft(accountsDraftFromStage(suggested));
                        }}>
                        <option value="">בחר שלב חינוך</option>
                        {MINISTRY_STAGE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                      {schoolForm.ministry_stage === MINISTRY_STAGE_OTHER && (
                        <input
                          type="text"
                          aria-label="שלב חינוך - אחר, פירוט"
                          placeholder="פירוט (לא חובה)"
                          value={schoolForm.ministry_stage_other_text || ""}
                          onChange={e => setSchoolForm(p => ({ ...p, ministry_stage_other_text: e.target.value }))}
                          className="input-field text-sm mt-1"
                          autoComplete="off"
                        />
                      )}
                    </div>

                    <div className={TILE_CLS}>
                      <span className={`${TILE_LABEL_CLS} block`}>חשבונות במערכת גפן</span>
                      <GefenAccountsEditor value={accountsDraft} onChange={setAccountsDraft}
                        idPrefix="school-gefen-account" showErrors={triedSave} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-district" className={TILE_LABEL_CLS}>מחוז</label>
                      <select id="school-district" className="input-field text-sm"
                        value={schoolForm.district}
                        onChange={e => setSchoolForm(p => ({ ...p, district: e.target.value }))}>
                        <option value="">בחר</option>
                        {DISTRICT_OPTIONS.map(d => <option key={d} value={d}>{d}</option>)}
                      </select>
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-address" className={TILE_LABEL_CLS}>כתובת</label>
                      <input id="school-address" className="input-field" autoComplete="off" value={schoolForm.address}
                        onChange={e => setSchoolForm(p => ({ ...p, address: e.target.value }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-education-authority" className={TILE_LABEL_CLS}>רשות חינוך</label>
                      <input id="school-education-authority" className="input-field" autoComplete="off" value={schoolForm.education_authority}
                        onChange={e => setSchoolForm(p => ({ ...p, education_authority: e.target.value }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-sector" className={TILE_LABEL_CLS}>מגזר</label>
                      <select id="school-sector" className="input-field text-sm"
                        value={schoolForm.sector}
                        onChange={e => setSchoolForm(p => ({ ...p, sector: e.target.value }))}>
                        {SECTOR_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-supervision" className={TILE_LABEL_CLS}>פיקוח</label>
                      <select id="school-supervision" className="input-field text-sm"
                        value={schoolForm.supervision}
                        onChange={e => setSchoolForm(p => ({ ...p, supervision: e.target.value }))}>
                        {SUPERVISION_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                    </div>

                    <div className={TILE_CLS}>
                      <span className={`${TILE_LABEL_CLS} block`}>שכבות לימוד</span>
                      <MultiSelectChips compact options={GRADE_LEVEL_OPTIONS}
                        selected={schoolForm.grade_levels || []}
                        onChange={v => setSchoolForm(p => ({ ...p, grade_levels: v }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <span className={`${TILE_LABEL_CLS} block`}>ימי לימוד</span>
                      <MultiSelectChips compact options={STUDY_DAY_OPTIONS}
                        selected={schoolForm.study_days || []}
                        onChange={v => setSchoolForm(p => ({ ...p, study_days: v }))} />
                    </div>

                    <div className={TILE_CLS}>
                      <label htmlFor="school-student-count" className={TILE_LABEL_CLS}>מס' תלמידים</label>
                      <input id="school-student-count" className="input-field" autoComplete="off" value={schoolForm.student_count}
                        onChange={e => setSchoolForm(p => ({ ...p, student_count: e.target.value.replace(/\D/g, "") }))}
                        inputMode="numeric" />
                    </div>

                    <SchoolProfileFieldTiles form={schoolForm} setForm={setSchoolForm} idPrefix="school"
                      tileCls={TILE_CLS} labelCls={TILE_LABEL_CLS} showErrors={triedSave} />
                  </div>

                  {/* Contact table — אנשי קשר */}
                  <div className="mt-10 mb-2 pt-6 border-t border-slate-200/60">
                    <div className={SECTION_HEADER_CLS}>
                      {sectionTitle(Phone, "אנשי קשר", "bg-indigo-50 text-indigo-600")}
                    </div>
                    {(() => {
                      const activeSlots = slotsForSchool({ ...schoolForm, stage: effectiveSchoolFormStage }, yearAdminForm.service_type);
                      const gefenFilesSlots = gefenFilesSlotsForSchool({ ...schoolForm, stage: effectiveSchoolFormStage });
                      const contactRows = [
                        effectiveSchoolFormStage === "sheshshnati" ? PRINCIPAL_TICHON_ROW : PRINCIPAL_SINGLE_ROW,
                        ...(effectiveSchoolFormStage === "sheshshnati" && !schoolForm.principal_same_person ? [PRINCIPAL_CHATIVA_ROW] : []),
                        SECRETARY_ROW,
                        ...(effectiveSchoolFormStage === "sheshshnati" && !schoolForm.secretary_same_person ? [SECRETARY_CHATIVA_ROW] : []),
                        FINANCE_ROW,
                        ...(effectiveSchoolFormStage === "sheshshnati" && !schoolForm.finance_same_person ? [FINANCE_CHATIVA_ROW] : []),
                      ];
                      const missingSlots = activeSlots.filter(slot => !schoolForm.meeting_coordinators?.[slot]);
                      const gefenRelatedServiceTypes = ["gefen", "gefen_current", "district", "takuma"];
                      const missingGefenFilesSlots = gefenRelatedServiceTypes.includes(yearAdminForm.service_type)
                        ? gefenFilesSlots.filter(slot => !resolveGefenFilesResponsibleForSlot(schoolForm, slot))
                        : [];
                      const colCount = 5 + activeSlots.length + gefenFilesSlots.length;
                      return (
                      <>
                    <table className="w-full text-sm border border-slate-200 border-collapse font-sans">
                      <thead>
                        {activeSlots.length > 1 ? (
                          <>
                            <tr className="bg-slate-100 divide-x divide-slate-200">
                              <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 whitespace-nowrap w-28 align-bottom"></th>
                              <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">שם</th>
                              <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">טלפון</th>
                              <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">מייל</th>
                              <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">יום חופשי</th>
                              <th colSpan={activeSlots.length} scope="colgroup" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 border-b border-slate-200">מתאם פגישות</th>
                              {gefenFilesSlots.length > 1 ? (
                                <th colSpan={gefenFilesSlots.length} scope="colgroup" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 border-b border-slate-200">
                                  <span className="inline-flex items-center justify-center gap-1">
                                    אחראי/ת קבצי גפן
                                    <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />
                                  </span>
                                </th>
                              ) : (
                                <th rowSpan={2} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap align-bottom">
                                  <span className="inline-flex items-center justify-center gap-1">
                                    אחראי/ת קבצי גפן
                                    <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />
                                  </span>
                                </th>
                              )}
                            </tr>
                            <tr className="bg-slate-100 divide-x divide-slate-200">
                              {activeSlots.map(slot => (
                                <th key={slot} scope="col" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{SLOT_LABELS[slot]}</th>
                              ))}
                              {gefenFilesSlots.length > 1 && gefenFilesSlots.map(slot => (
                                <th key={slot} scope="col" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{GEFEN_FILES_SLOT_LABELS[slot]}</th>
                              ))}
                            </tr>
                          </>
                        ) : (
                          <tr className="bg-slate-100 divide-x divide-slate-200">
                            <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 whitespace-nowrap w-28"></th>
                            <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">שם</th>
                            <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">טלפון</th>
                            <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">מייל</th>
                            <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">יום חופשי</th>
                            {activeSlots.map(slot => (
                              <th key={slot} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{SLOT_LABELS[slot]}</th>
                            ))}
                            {gefenFilesSlots.map((slot, idx) => (
                              <th key={slot} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">
                                <span className="inline-flex items-center justify-center gap-1">
                                  {GEFEN_FILES_SLOT_LABELS[slot]}
                                  {idx === 0 && <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />}
                                </span>
                              </th>
                            ))}
                          </tr>
                        )}
                      </thead>
                      <tbody className="divide-y divide-slate-200">
                        {contactRows.map(row => (
                          <tr key={row.nameField + row.slotRoleKey} className="divide-x divide-slate-200">
                            <td className="py-3 pr-1 text-sm font-normal text-gray-900 align-top">{row.label}</td>
                            <td className="py-3 px-2">
                              <label htmlFor={`contact-name-${row.slotRoleKey}`} className="sr-only">{row.label} שם</label>
                              <input
                                id={`contact-name-${row.slotRoleKey}`}
                                className="input-field text-sm"
                                autoComplete="off"
                                value={schoolForm[row.nameField]}
                                onChange={e => setSchoolForm(p => ({ ...p, [row.nameField]: e.target.value }))}
                                placeholder="שם..."
                              />
                            </td>
                            <td className="py-3 px-2">
                              <label htmlFor={`contact-phone-${row.slotRoleKey}`} className="sr-only">{row.label} טלפון</label>
                              <input
                                id={`contact-phone-${row.slotRoleKey}`}
                                className={`input-field text-sm ${schoolForm[row.phoneField] && validateSecretaryPhone(schoolForm[row.phoneField]) ? "border-red-400" : ""}`}
                                autoComplete="off"
                                value={schoolForm[row.phoneField]}
                                onChange={e => setSchoolForm(p => ({
                                  ...p,
                                  [row.phoneField]: e.target.value.replace(/\D/g, "").slice(0, 10),
                                }))}
                                placeholder="טלפון..."
                                dir="ltr"
                                inputMode="numeric"
                              />
                              {schoolForm[row.phoneField] && validateSecretaryPhone(schoolForm[row.phoneField]) && (
                                <span className="text-xs text-red-500 block mt-0.5" role="alert">{validateSecretaryPhone(schoolForm[row.phoneField])}</span>
                              )}
                            </td>
                            <td className="py-3 px-2">
                              <label htmlFor={`contact-email-${row.slotRoleKey}`} className="sr-only">{row.label} מייל</label>
                              <input
                                id={`contact-email-${row.slotRoleKey}`}
                                className="input-field text-sm"
                                autoComplete="off"
                                value={schoolForm[row.emailField]}
                                onChange={e => setSchoolForm(p => ({ ...p, [row.emailField]: e.target.value }))}
                                placeholder="מייל..."
                                dir="ltr"
                                type="email"
                              />
                            </td>
                            <td className="py-3 px-2">
                              <MultiSelectChips compact options={WEEKDAY_OPTIONS}
                                selected={schoolForm[row.dayOffField] || []}
                                onChange={v => setSchoolForm(p => ({ ...p, [row.dayOffField]: v }))} />
                            </td>
                            {activeSlots.map(slot => (
                              <td key={slot} className="py-3 px-2 text-center">
                                <label htmlFor={`admin-coord-${slot}-${row.slotRoleKey}`} className="sr-only">{row.label} — אחראי/ת לתיאום פגישות {SLOT_LABELS[slot]}</label>
                                <input id={`admin-coord-${slot}-${row.slotRoleKey}`} type="checkbox"
                                  className="w-4 h-4 accent-blue-600"
                                  checked={schoolForm.meeting_coordinators?.[slot] === row.slotRoleKey}
                                  disabled={!schoolForm[row.nameField]}
                                  onChange={e => setSchoolForm(p => ({
                                    ...p,
                                    meeting_coordinators: { ...p.meeting_coordinators, [slot]: e.target.checked ? row.slotRoleKey : null },
                                  }))} />
                              </td>
                            ))}
                            {gefenFilesSlots.map(slot => (
                              <td key={slot} className="py-3 px-2 text-center">
                                <label htmlFor={`admin-gefen-files-${slot}-${row.slotRoleKey}`} className="sr-only">{row.label} — אחראי/ת קבצי גפן {GEFEN_FILES_SLOT_LABELS[slot]}</label>
                                <input id={`admin-gefen-files-${slot}-${row.slotRoleKey}`} type="checkbox"
                                  className="w-4 h-4 accent-sky-600"
                                  checked={schoolForm.gefen_files_responsible?.[slot] === row.slotRoleKey}
                                  disabled={!schoolForm[row.nameField] || !schoolForm[row.emailField]}
                                  onChange={e => setSchoolForm(p => ({
                                    ...p,
                                    gefen_files_responsible: { ...p.gefen_files_responsible, [slot]: e.target.checked ? row.slotRoleKey : null },
                                  }))} />
                              </td>
                            ))}
                          </tr>
                        ))}

                        {effectiveSchoolFormStage === "sheshshnati" && (
                          <tr className="divide-x divide-slate-200">
                            <td></td>
                            <td colSpan={4 + activeSlots.length + gefenFilesSlots.length} className="py-3 px-2">
                              <div className="flex flex-col gap-1.5">
                                <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                                  <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                                    checked={!!schoolForm.principal_same_person}
                                    onChange={e => setSchoolForm(p => ({ ...p, principal_same_person: e.target.checked }))} />
                                  אותו מנהל/ת לשתי החטיבות
                                </label>
                                <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                                  <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                                    checked={!!schoolForm.secretary_same_person}
                                    onChange={e => setSchoolForm(p => ({ ...p, secretary_same_person: e.target.checked }))} />
                                  אות/ה מנהלנ/ית לשתי החטיבות
                                </label>
                                <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                                  <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                                    checked={!!schoolForm.finance_same_person}
                                    onChange={e => setSchoolForm(p => ({ ...p, finance_same_person: e.target.checked }))} />
                                  אות/ה אחראי/ת כספים לשתי החטיבות
                                </label>
                              </div>
                            </td>
                          </tr>
                        )}

                        {/* Extra contact rows */}
                        {(schoolForm.extra_contacts || []).map((ec, i) => (
                          <tr key={`extra-${i}`} className="divide-x divide-slate-200">
                            <td className="py-3 pr-1">
                              <label htmlFor={`extra-role-${i}`} className="sr-only">תפקיד</label>
                              <input id={`extra-role-${i}`} className="input-field text-sm" value={ec.role}
                                onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], role: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                                autoComplete="off" placeholder="תפקיד..." />
                            </td>
                            <td className="py-3 px-2">
                              <label htmlFor={`extra-name-${i}`} className="sr-only">שם</label>
                              <input id={`extra-name-${i}`} className="input-field text-sm" value={ec.name}
                                onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], name: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                                autoComplete="off" placeholder="שם..." />
                            </td>
                            <td className="py-3 px-2">
                              <label htmlFor={`extra-phone-${i}`} className="sr-only">טלפון</label>
                              <input id={`extra-phone-${i}`} className="input-field text-sm" value={ec.phone}
                                onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], phone: e.target.value.replace(/\D/g, "").slice(0, 10) }; return { ...p, extra_contacts: ec2 }; })}
                                dir="ltr" inputMode="numeric" autoComplete="off" placeholder="טלפון..." />
                            </td>
                            <td className="py-3 px-2">
                              <div className="flex items-center gap-1">
                                <label htmlFor={`extra-email-${i}`} className="sr-only">מייל</label>
                                <input id={`extra-email-${i}`} className="input-field text-sm" value={ec.email}
                                  onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], email: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                                  dir="ltr" type="email" autoComplete="off" placeholder="מייל..." />
                                <button type="button"
                                  onClick={() => setSchoolForm(p => {
                                    let coord = p.meeting_coordinator;
                                    if (coord === `extra:${i}`) coord = null;
                                    else if (coord?.startsWith("extra:")) {
                                      const j = Number(coord.split(":")[1]);
                                      if (j > i) coord = `extra:${j - 1}`;
                                    }
                                    const remapRef = ref => {
                                      if (ref === `extra:${i}`) return null;
                                      if (typeof ref === "string" && ref.startsWith("extra:")) {
                                        const j = Number(ref.split(":")[1]);
                                        if (j > i) return `extra:${j - 1}`;
                                      }
                                      return ref;
                                    };
                                    const coordinators = Object.fromEntries(
                                      Object.entries(p.meeting_coordinators || {}).map(([slot, ref]) => [slot, remapRef(ref)])
                                    );
                                    const gefenFilesResponsible = Object.fromEntries(
                                      Object.entries(p.gefen_files_responsible || {}).map(([slot, ref]) => [slot, remapRef(ref)])
                                    );
                                    return { ...p, extra_contacts: (p.extra_contacts || []).filter((_, j) => j !== i), meeting_coordinator: coord, meeting_coordinators: coordinators, gefen_files_responsible: gefenFilesResponsible };
                                  })}
                                  className="text-slate-400 hover:text-red-500 flex-shrink-0 mr-1 text-base leading-none"
                                  aria-label="הסר שורת איש קשר">✕</button>
                              </div>
                            </td>
                            <td className="py-3 px-2">
                              <MultiSelectChips compact options={WEEKDAY_OPTIONS}
                                selected={ec.day_off || []}
                                onChange={v => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], day_off: v }; return { ...p, extra_contacts: ec2 }; })} />
                            </td>
                            {activeSlots.map(slot => (
                              <td key={slot} className="py-3 px-2 text-center">
                                <label htmlFor={`admin-coord-${slot}-extra-${i}`} className="sr-only">איש קשר נוסף {i + 1} — אחראי/ת לתיאום פגישות {SLOT_LABELS[slot]}</label>
                                <input id={`admin-coord-${slot}-extra-${i}`} type="checkbox"
                                  className="w-4 h-4 accent-blue-600"
                                  checked={schoolForm.meeting_coordinators?.[slot] === `extra:${i}`}
                                  disabled={!ec.name}
                                  onChange={e => setSchoolForm(p => ({
                                    ...p,
                                    meeting_coordinators: { ...p.meeting_coordinators, [slot]: e.target.checked ? `extra:${i}` : null },
                                  }))} />
                              </td>
                            ))}
                            {gefenFilesSlots.map(slot => (
                              <td key={slot} className="py-3 px-2 text-center">
                                <label htmlFor={`admin-gefen-files-${slot}-extra-${i}`} className="sr-only">איש קשר נוסף {i + 1} — אחראי/ת קבצי גפן {GEFEN_FILES_SLOT_LABELS[slot]}</label>
                                <input id={`admin-gefen-files-${slot}-extra-${i}`} type="checkbox"
                                  className="w-4 h-4 accent-sky-600"
                                  checked={schoolForm.gefen_files_responsible?.[slot] === `extra:${i}`}
                                  disabled={!ec.name || !ec.email}
                                  onChange={e => setSchoolForm(p => ({
                                    ...p,
                                    gefen_files_responsible: { ...p.gefen_files_responsible, [slot]: e.target.checked ? `extra:${i}` : null },
                                  }))} />
                              </td>
                            ))}
                          </tr>
                        ))}

                        {/* Add contact button */}
                        {(schoolForm.extra_contacts || []).length < 3 && (
                          <tr>
                            <td colSpan={colCount} className="pt-3 pb-1">
                              <button type="button"
                                onClick={() => setSchoolForm(p => ({ ...p, extra_contacts: [...(p.extra_contacts || []), { role: "", name: "", phone: "", email: "" }] }))}
                                className={`${OUTLINE_BTN_CLS} inline-flex items-center gap-1`}>
                                <span aria-hidden="true">+</span> הוסף איש קשר
                              </button>
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                    {triedSave && missingSlots.length > 0 && (
                      <p className="text-xs text-red-500 mt-1.5" role="alert">יש לבחור אחראי/ת לתיאום פגישות עבור: {missingSlots.map(s => SLOT_LABELS[s]).join(", ")}</p>
                    )}
                    {missingGefenFilesSlots.length > 0 && (
                      <div className="bg-amber-50 border border-amber-200 rounded-xl p-3 text-sm text-amber-800 mt-2">
                        לא הוגדר/ה אחראי/ת קבצי גפן (עם כתובת מייל) עבור: {missingGefenFilesSlots.map(s => GEFEN_FILES_SLOT_LABELS[s]).join(", ")}. פגישות גפן/מחוז/תקומה עתידיות לא ישלחו בקשת קבצים אוטומטית לאיש קשר זה.
                      </div>
                    )}
                      </>
                      );
                    })()}
                  </div>

                  {/* פרטי ליווי — school_year_admin_data fields, same tiles as SchoolPage.jsx/AddSchoolPage.jsx */}
                  <div className="mt-10 pt-6 border-t border-slate-200/60">
                    <div className={SECTION_HEADER_CLS}>
                      {sectionTitle(Handshake, "פרטי ליווי", "bg-emerald-50 text-emerald-600")}
                    </div>
                    {yearAdminLoadState === "loading" && (
                      <p role="status" aria-label="טוען נתוני ליווי" className="text-xs text-slate-500 mb-2">טוען נתוני ליווי...</p>
                    )}
                    {yearAdminLoadState === "failed" && (
                      <p role="alert" className="text-xs text-red-600 mb-2">לא ניתן לטעון את נתוני הליווי — סגור ופתח מחדש את העריכה. שינויים בפרטי הליווי לא יישמרו כעת.</p>
                    )}
                    <div className="grid grid-cols-3 gap-3">
                      <div className={TILE_CLS}>
                        <label htmlFor="admin-ys-client-status" className={TILE_LABEL_CLS}>סטטוס לקוח</label>
                        <select id="admin-ys-client-status" className="input-field text-sm" disabled={yearAdminLocked}
                          value={yearAdminForm.client_status || ""}
                          onChange={e => setYearAdminForm(p => ({ ...p, client_status: e.target.value || null }))}>
                          <option value="">בחר</option>
                          {CLIENT_STATUS_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                        </select>
                      </div>

                      <div className={TILE_CLS}>
                        <label htmlFor="admin-ys-service-type" className={TILE_LABEL_CLS}>סוג שירות</label>
                        <select id="admin-ys-service-type" className="input-field text-sm" disabled={yearAdminLocked}
                          value={yearAdminForm.service_type || ""}
                          onChange={e => setYearAdminForm(p => ({ ...p, service_type: e.target.value || null }))}>
                          <option value="">בחר</option>
                          {SERVICE_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                        </select>
                      </div>

                      <div className={TILE_CLS}>
                        <label htmlFor="admin-ys-order-amount" className={TILE_LABEL_CLS}>מחיר כולל מע"מ</label>
                        <input id="admin-ys-order-amount" className="input-field text-sm" type="text" inputMode="numeric" autoComplete="off"
                          key={`admin-ys-order-amount-${yearAdminLoadVersion}`} disabled={yearAdminLocked}
                          defaultValue={formatAmount(yearAdminForm.order_amount_gefen)}
                          onBlur={e => {
                            const v = parseAmount(e.target.value);
                            e.target.value = formatAmount(v);
                            setYearAdminForm(p => ({ ...p, order_amount_gefen: v }));
                          }} />
                      </div>

                      <div className={TILE_CLS}>
                        <span className={TILE_LABEL_CLS}>אמצעי הזמנה</span>
                        <div className={yearAdminLocked ? "pointer-events-none opacity-60" : ""} aria-disabled={yearAdminLocked || undefined}>
                          <MultiSelectChips compact options={FUNDING_METHOD_OPTIONS}
                            selected={yearAdminForm.order_method || []}
                            onChange={v => setYearAdminForm(p => ({ ...p, order_method: v.length ? v : [] }))} />
                        </div>
                        {(yearAdminForm.order_method || []).includes("other") && (
                          <input
                            type="text"
                            aria-label="אמצעי הזמנה - אחר, פירוט"
                            placeholder="פירוט (לא חובה)"
                            className="input-field text-sm mt-1"
                            key={`admin-ys-order-other-${yearAdminLoadVersion}`} disabled={yearAdminLocked}
                            defaultValue={yearAdminForm.order_method_other_text || ""}
                            onBlur={e => {
                              const v = e.target.value.trim();
                              setYearAdminForm(p => ({ ...p, order_method_other_text: v || null }));
                            }} />
                        )}
                      </div>

                      <div className={`${TILE_CLS} col-span-2`}>
                        <span className={`${TILE_LABEL_CLS} inline-flex items-center gap-1.5`}>
                          גישה
                          <span title="בחר למי תהיה גישה לצפות בנתוני בית הספר. 'כולם' מאפשר לכל היועצים במערכת לראות את בית הספר."
                            className="w-4 h-4 rounded-full border border-slate-300 text-slate-400 text-xs flex items-center justify-center flex-shrink-0 cursor-help"
                            aria-label="מידע על הגדרת גישה">?</span>
                        </span>
                        <AccessSelector
                          restrictTo={schoolForm.restrict_access_to}
                          users={users}
                          loadingUsers={loadingUsers}
                          onChange={val => { setAccessLinkedToAdvisors(false); setSchoolForm(p => ({ ...p, restrict_access_to: val })); }}
                          onSelectAdvisors={() => setAccessLinkedToAdvisors(true)}
                          schoolAdvisors={draftLinkedAdvisorIds.map(id => users.find(u => u.id === id)).filter(Boolean)}
                        />
                      </div>
                    </div>

                    {/* יועצים מלווים — per-service-type advisor editor (גפן/שוטף/מחוז) */}
                    <div className="mt-6 pt-6 border-t border-slate-200/60">
                      <div className={SECTION_HEADER_CLS}>
                        {sectionTitle(UsersRound, "יועצים מלווים", "bg-violet-50 text-violet-600")}
                      </div>
                      <div className="grid grid-cols-3 gap-4">
                        {SERVICE_TYPE_TABS.map(({ key, label }) => {
                          const isRequired = activeServiceTypes(yearAdminForm.service_type).includes(key);
                          const isPending = (schoolForm.advisor_pending_types || []).includes(key) && draftTypedAdvisorIds[key].length === 0;
                          const invalid = triedSave && isRequired && draftTypedAdvisorIds[key].length === 0 && !isPending;
                          return (
                            <div key={key} className="bg-slate-50/70 border border-slate-200/70 rounded-xl p-3">
                              <p className="text-sm font-semibold text-slate-700 text-center mb-3">
                                {label}{isRequired && <span className="text-red-500"> *</span>}
                              </p>
                              <div style={{ display: "grid", gridTemplateColumns: "max-content 1fr", columnGap: 10, alignItems: "start" }}>
                                <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">יועץ מלווה:</span>
                                <div className="py-0.5">
                                  <AdvisorSearch compact schoolId={editingSchool ? editingSchool.id : "new"}
                                    selectedIds={draftTypedAdvisorIds[key]} users={users} loadingUsers={loadingUsers}
                                    onChange={ids => setDraftTypedAdvisorIds(p => ({ ...p, [key]: ids }))}
                                    onRetry={loadUsers} invalid={invalid} pending={isPending}
                                    onPendingChange={on => {
                                      if (on) setDraftTypedAdvisorIds(p => ({ ...p, [key]: [] }));
                                      setSchoolForm(f => ({
                                        ...f,
                                        advisor_pending_types: on
                                          ? [...new Set([...(f.advisor_pending_types || []), key])]
                                          : (f.advisor_pending_types || []).filter(t => t !== key),
                                      }));
                                    }} />
                                  {invalid && (
                                    <span className="text-xs text-red-500 mt-1 block" role="alert">יש לבחור לפחות יועץ אחד, או לסמן "טרם הוגדר"</span>
                                  )}
                                </div>

                                <label htmlFor={`admin-ys-alloc-${key}`} className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">הקצאת פגישות:</label>
                                <div className="py-0.5">
                                  <input id={`admin-ys-alloc-${key}`} type="number" min="0" className="input-field text-sm" disabled={yearAdminLocked}
                                    value={yearAdminForm[`meeting_allocation_${key}`] ?? ""}
                                    onChange={e => {
                                      const v = e.target.value === "" ? null : Number(e.target.value);
                                      setYearAdminForm(p => ({ ...p, [`meeting_allocation_${key}`]: v }));
                                    }} />
                                </div>

                                <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">תוכנית עבודה:</span>
                                <div className="py-0.5 flex items-center gap-2 min-w-0">
                                  <span className="text-sm text-slate-700 truncate" title={planTypeSummary(yearAdminForm.meeting_plan, key) || undefined}>
                                    {planTypeSummary(yearAdminForm.meeting_plan, key) || "—"}
                                  </span>
                                  <button type="button" disabled={yearAdminLocked} onClick={() => setFormPlanType(key)}
                                    className="shrink-0 text-xs px-2.5 py-1 rounded-lg border border-slate-300 hover:bg-white disabled:opacity-40"
                                    aria-label={`עריכת תוכנית עבודה ${label}`}>עריכה</button>
                                </div>

                                <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">זמן לפגישה:</span>
                                <div className="py-0.5">
                                  <HourMinuteInput idPrefix={`admin-ys-duration-${key}`} label={`זמן לפגישה [${label}]`}
                                    minutes={yearAdminForm[`meeting_duration_${key}`] ?? null} disabled={yearAdminLocked}
                                    onChange={v => setYearAdminForm(p => ({ ...p, [`meeting_duration_${key}`]: v }))} />
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  </div>

                  {formPlanType && (
                    <MeetingPlanModal
                      types={planTypesForCard(yearAdminForm.service_type,
                        PLAN_TYPES.filter(t => draftTypedAdvisorIds[t]?.length), formPlanType)}
                      plan={yearAdminForm.meeting_plan}
                      allocations={Object.fromEntries(PLAN_TYPES.map(t => [t, yearAdminForm[`meeting_allocation_${t}`]]))}
                      saveLabel="אישור"
                      academicYear={DEFAULT_ACADEMIC_YEAR}
                      onSave={plan => { setYearAdminForm(p => ({ ...p, meeting_plan: plan })); setFormPlanType(null); }}
                      onClose={() => setFormPlanType(null)}
                    />
                  )}

                  <div className="flex items-center justify-center gap-3 mt-5">
                    <button onClick={saveSchool} disabled={savingSchool} className={`${editingSchool ? "btn-green-light" : "btn-blue"} text-sm px-5 py-2`}>
                      {savingSchool ? "שומר..." : editingSchool ? "שמור שינויים" : "שמור"}
                    </button>
                    <button onClick={() => { setShowSchoolForm(false); setDraftTypedAdvisorIds(originalTypedAdvisorIds); resetYearAdminForm(); }} className="btn-ghost text-sm px-5 py-2">ביטול</button>
                  </div>
                </div>
              )}

              {!showSchoolForm && loadingSchools && (
                <div role="status" aria-label="טוען בתי ספר" className="flex justify-center py-10">
                  <div aria-hidden="true" className="spinner w-8 h-8" />
                </div>
              )}

              {!showSchoolForm && (
              <>
              <input ref={adminContractInputRef} type="file" className="hidden" onChange={handleContractFileChange} aria-label="העלאת קובץ חוזה" />

              <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
                <div className="flex items-center gap-2 flex-wrap">
                  <label htmlFor="admin-schools-search" className="sr-only">חיפוש בתי ספר</label>
                  <input
                    id="admin-schools-search"
                    type="text"
                    value={adminSearchQuery}
                    onChange={e => setAdminSearchQuery(e.target.value)}
                    placeholder="חיפוש לפי שם, סמל או עיר..."
                    className="input-field text-sm w-56"
                  />
                </div>
                <AcademicYearSelector value={adminAcademicYear} onChange={setAdminAcademicYear} />
              </div>

              {schools.some(s => s.status === "pending_deletion") && (
                <h3 className="text-sm font-semibold text-slate-500 mb-3 flex items-center gap-2">
                  🏫 בתי ספר פעילים ({sortedAdminSchools.length !== activeAdminSchools.length
                    ? `מוצגים ${sortedAdminSchools.length} מתוך ${activeAdminSchools.length}`
                    : activeAdminSchools.length})
                </h3>
              )}

              {/* Column filters are persisted per device, so always show which ones are active and
                  how to drop them — otherwise a stray click can leave the table silently empty. */}
              {adminColumnFilterActiveKeys.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 mb-3 px-3 py-2 rounded-xl bg-blue-50 border border-blue-100 text-sm" role="group" aria-label="סינונים פעילים בטבלה">
                  <span className="font-medium text-blue-800">
                    סינונים פעילים · מוצגים {sortedAdminSchools.length} מתוך {activeAdminSchools.length}:
                  </span>
                  {adminColumnFilterActiveKeys.map(key => {
                    const meta = ADMIN_FILTER_META_BY_KEY[key];
                    const label = meta?.label || key;
                    const summary = describeColumnFilter(adminColumnFilters[key], meta?.fmt, adminFilterValueOptions[key]);
                    return (
                      <span key={key} className="inline-flex items-center gap-1 pl-1 pr-2.5 py-0.5 rounded-full bg-white border border-blue-200 text-blue-800">
                        <span><span className="font-medium">{label}</span>{summary && `: ${summary}`}</span>
                        <button
                          type="button"
                          onClick={() => setAdminColumnFilters(prev => { const next = { ...prev }; delete next[key]; return next; })}
                          className="w-5 h-5 rounded-full hover:bg-blue-100 leading-none"
                          aria-label={`הסר סינון: ${label}`}
                        >
                          ✕
                        </button>
                      </span>
                    );
                  })}
                  <button type="button" onClick={() => setAdminColumnFilters({})} className="text-blue-700 underline hover:text-blue-900 mr-1">
                    נקה הכל
                  </button>
                </div>
              )}

              <div className="glass-card rounded-2xl overflow-hidden relative mb-3">
                {loadingYearAdminData && sortedAdminSchools.length === 0 ? (
                  <div role="status" aria-label="טוען נתוני ניהול" className="flex justify-center py-10">
                    <div aria-hidden="true" className="spinner w-8 h-8" />
                  </div>
                ) : (
                  // The header (with its filter buttons) is rendered even when nothing matches, so a
                  // filter can always be undone. min-h keeps room for a filter popover in that case.
                  <div ref={adminTableScrollRef} className={`overflow-auto dash-scroll-x max-h-[70vh] ${sortedAdminSchools.length === 0 ? "min-h-[420px]" : ""}`}>
                    <table className="w-full text-sm border-collapse">
                      <thead>
                        <tr
                          className="border-b border-slate-200"
                          style={STICKY_HEADER_ROW_STYLE}
                        >
                          <th scope="col" className="text-right px-5 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap"
                            style={STICKY_HEADER_FIRST_CELL_STYLE}>
                            <div className="flex items-center justify-between gap-1">
                              <span>שם מוסד</span>
                              <ColumnHeaderFilter colDef={ADMIN_NAME_META} columnFilters={adminColumnFilters} setColumnFilters={setAdminColumnFilters}
                                sortSpecs={adminSortSpecs} setSortSpecs={setAdminSortSpecs} openKey={openAdminFilterKey} setOpenKey={setOpenAdminFilterKey}
                                baseDisplayRows={adminFilterRows} allFilterMeta={ADMIN_FILTER_META} />
                            </div>
                          </th>
                          {visibleAdminColOrder.map((key, i) => {
                            const col = ADMIN_ALL_COLUMNS.find(c => c.key === key);
                            const isLast = i === visibleAdminColOrder.length - 1;
                            const bulkEligible = bulkFieldKind(key) !== null;
                            const isBulkColumn = bulkEditMode && bulkSelection.field === key;
                            return (
                              <th key={key} scope="col"
                                className={`text-right px-4 py-3 font-semibold select-none text-slate-900 whitespace-nowrap ${isLast ? "" : "border-l border-slate-200"} ${isBulkColumn ? "bg-blue-50" : ""}`}>
                                <div className="flex items-center gap-1">
                                  {bulkEditMode && bulkEligible && (
                                    <label className="flex items-center cursor-pointer" title="בחר הכל בעמודה">
                                      <span className="sr-only">בחר הכל בעמודה {col.label}</span>
                                      <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                                        checked={isBulkColumn && bulkSelection.schoolIds.size === sortedAdminSchools.length && sortedAdminSchools.length > 0}
                                        onChange={() => {
                                          if (isBulkColumn && bulkSelection.schoolIds.size === sortedAdminSchools.length) clearBulkSelection();
                                          else selectAllInBulkColumn(key, sortedAdminSchools.map(s => s.id));
                                        }} />
                                    </label>
                                  )}
                                  <span className="whitespace-nowrap flex-1">{col.label}</span>
                                  <ColumnHeaderFilter colDef={ADMIN_FILTER_META_BY_KEY[key]} columnFilters={adminColumnFilters} setColumnFilters={setAdminColumnFilters}
                                    sortSpecs={adminSortSpecs} setSortSpecs={setAdminSortSpecs} openKey={openAdminFilterKey} setOpenKey={setOpenAdminFilterKey}
                                    baseDisplayRows={adminFilterRows} allFilterMeta={ADMIN_FILTER_META} />
                                </div>
                              </th>
                            );
                          })}
                        </tr>
                      </thead>
                      {(() => {
                        const virtualItems = adminRowVirtualizer.getVirtualItems();
                        const totalSize = adminRowVirtualizer.getTotalSize();
                        const padTop = virtualItems.length ? virtualItems[0].start : 0;
                        const padBottom = virtualItems.length ? totalSize - virtualItems[virtualItems.length - 1].end : 0;
                        const vColSpan = visibleAdminColOrder.length + 1;
                        if (sortedAdminSchools.length === 0) {
                          const hasFilter = adminColumnFilterActiveKeys.length > 0 || !!debouncedAdminSearch.trim();
                          return (
                            <tbody>
                              <tr>
                                <td colSpan={vColSpan} className="p-8 text-center">
                                  <p className="text-slate-500">{hasFilter ? "לא נמצאו בתי ספר התואמים לסינון" : "לא נמצאו בתי ספר"}</p>
                                  {adminColumnFilterActiveKeys.length > 0 && (
                                    <button
                                      type="button"
                                      onClick={() => setAdminColumnFilters({})}
                                      className="mt-3 px-4 py-1.5 rounded-full text-sm font-medium bg-blue-600 text-white hover:bg-blue-700"
                                    >
                                      נקה את כל הסינונים בעמודות
                                    </button>
                                  )}
                                </td>
                              </tr>
                            </tbody>
                          );
                        }
                        return (
                          <>
                            {padTop > 0 && (
                              <tbody aria-hidden="true"><tr style={{ height: `${padTop}px` }}><td colSpan={vColSpan} style={{ padding: 0, border: 0 }} /></tr></tbody>
                            )}
                            {virtualItems.map(vi => {
                              const school = sortedAdminSchools[vi.index];
                              if (!school) return null;
                              return (
                                <tbody key={school.id} data-index={vi.index} data-row-key={school.id}
                                  ref={adminRowVirtualizer.measureElement}>
                                  <SchoolRow
                                    school={school}
                                    yad={yearAdminData[school.id] || EMPTY_OBJ}
                                    academicYear={adminAcademicYear}
                                    visibleAdminColOrder={visibleAdminColOrder}
                                    editingNotesKey={editingAdminNotesKey}
                                    setEditingNotesKey={setEditingAdminNotesKey}
                                    quarterlyForSchool={quarterlyNotesSummary[school.id]}
                                    handlers={rowHandlers}
                                    bulkEditMode={bulkEditMode}
                                    bulkSelection={bulkSelection}
                                    users={users}
                                    loadingUsers={loadingUsers}
                                  />
                                </tbody>
                              );
                            })}
                            {padBottom > 0 && (
                              <tbody aria-hidden="true"><tr style={{ height: `${padBottom}px` }}><td colSpan={vColSpan} style={{ padding: 0, border: 0 }} /></tr></tbody>
                            )}
                          </>
                        );
                      })()}
                    </table>
                  </div>
                )}
              </div>

              {(() => {
                // Only schools the national directory doesn't know land here — deleting a
                // directory school returns it to the directory (schools_router._soft_delete_school).
                const trueDeleted = schools.filter(s => s.status === "pending_deletion");

                const RestoreBtn = ({ school }) => myRole === "owner" && (
                  <button
                    onClick={() => restoreSchool(school.id)}
                    className="btn-ghost text-xs px-3 py-1.5 text-emerald-700 border border-emerald-200 hover:bg-emerald-50"
                    aria-label={`שחזר את ${school.name}`}
                  >
                    שחזר
                  </button>
                );
                const IdentityRow = ({ school }) => (
                  <div className="flex items-center gap-3 flex-wrap">
                    <span className="font-bold text-slate-900">{school.name}</span>
                    {school.symbol && <span className="text-xs text-slate-500 bg-slate-100 px-2 py-0.5 rounded-full">סמל {school.symbol}</span>}
                    {school.city && <span className="text-xs text-slate-800">{school.city}</span>}
                  </div>
                );
                const Chevron = ({ open }) => (
                  <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"
                    style={{ transform: open ? "rotate(90deg)" : "none", transition: "transform .15s" }}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M9 6l6 6-6 6" />
                  </svg>
                );

                return (
                  <>
                    {trueDeleted.length > 0 && (
                      <div className="mt-8">
                        <button type="button" onClick={() => setRecycleBinOpen(o => !o)}
                          aria-expanded={recycleBinOpen}
                          className="text-sm font-semibold text-slate-500 mb-3 flex items-center gap-2 hover:text-slate-700">
                          <Chevron open={recycleBinOpen} />
                          🗑️ סל מחזור ({trueDeleted.length})
                        </button>
                        {recycleBinOpen && (
                          <div className="flex flex-col gap-3">
                            {trueDeleted.map(school => {
                              return (
                                <div key={school.id} className="glass-card rounded-2xl overflow-hidden opacity-50 grayscale">
                                  <div className="flex items-center justify-between px-6 py-4 gap-4">
                                    <div className="flex-1 min-w-0">
                                      <div className="flex items-center gap-3 flex-wrap">
                                        <IdentityRow school={school} />
                                        <span className="text-xs px-2 py-0.5 rounded-full bg-red-100 text-red-700 font-medium">בסל מחזור</span>
                                      </div>
                                    </div>
                                    <RestoreBtn school={school} />
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}
                  </>
                );
              })()}
              </>
              )}
            </div>
          )}

          {/* Users Tab */}
          {activeTab === "users" && (
            <div>
              <div className="flex items-center justify-between gap-3 mb-4">
                <ColumnPickerButton
                  columns={userPickerColumns}
                  storageKey={USERS_COL_LS_KEY}
                  colVisible={userColVisible}
                  setColVisible={setUserColVisible}
                />
                {(myRole === "owner" || canInviteUsers) && (
                  <button onClick={() => setShowAddUserModal(true)} className="btn-blue text-sm px-4 py-2">
                    הוסף משתמש
                  </button>
                )}
              </div>

              {showAddUserModal && (myRole === "owner" || canInviteUsers) && (
                <AddUserModal
                  inviteForm={inviteForm}
                  setInviteForm={setInviteForm}
                  myRole={myRole}
                  inviteUser={inviteUser}
                  inviting={inviting}
                  inviteMsg={inviteMsg}
                  WORK_PHONE_REGEX={WORK_PHONE_REGEX}
                  userImportRef={userImportRef}
                  handleUserImport={handleUserImport}
                  importingUsers={importingUsers}
                  userImportProgressMsg={userImportProgressMsg}
                  userImportResult={userImportResult}
                  onClose={() => setShowAddUserModal(false)}
                />
              )}

              {loadingUsers && (
                <div role="status" aria-label="טוען משתמשים" className="flex justify-center py-10">
                  <div aria-hidden="true" className="spinner w-8 h-8" />
                </div>
              )}

              {roleError && (
                <p role="alert" className="text-sm text-red-600 font-medium bg-red-50 border border-red-200 rounded-xl px-4 py-3 mb-3">
                  {roleError}
                </p>
              )}

              {!loadingUsers && (
                <p className="text-sm text-slate-500 mb-2">
                  {displayUsers.length === users.length
                    ? `סה"כ ${users.length} משתמשים`
                    : `סה"כ ${displayUsers.length} משתמשים מתוך ${users.length}`}
                </p>
              )}

              <div className="glass-card rounded-2xl overflow-hidden">
                <div className="overflow-auto dash-scroll-x max-h-[70vh]">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-slate-100" style={STICKY_HEADER_ROW_STYLE}>
                      {userTh("role")}
                      {userTh("full_name")}
                      {userTh("email")}
                      {userTh("work_phone")}
                      {userTh("control_domains")}
                      {userTh("birth_date")}
                      {userTh("overrides", { center: true })}
                      {voicenterEnabled && userTh("voicenter")}
                      {userTh("gefen_support_count", { center: true })}
                      {userTh("current_support_count", { center: true })}
                      {userTh("district_support_count", { center: true })}
                      {userTh("status")}
                    </tr>
                  </thead>
                  <tbody>
                    {displayUsers.map(u => (
                      <tr key={u.id} className="border-b border-slate-50 hover:bg-slate-50 transition-colors">
                        {isUserColVisible("role") && (
                        <td className="px-5 py-3 whitespace-nowrap">
                          <RoleSelect
                            value={u.role}
                            onChange={v => requestRoleChange(u, v)}
                            disabled={canChangeRole !== true || (myRole === "manager" && u.role === "owner") || (myRole === "manager" && u.id === myUserId)}
                            ariaLabel={`תפקיד ${u.full_name || u.email}`}
                            title={
                              myRole === "manager" && u.id === myUserId ? "מנהל לא יכול לשנות את תפקיד עצמו" :
                              canChangeRole !== true ? "אין הרשאה לשנות תפקידים" :
                              myRole === "manager" && u.role === "owner" ? "מנהל לא יכול לשנות תפקיד של בעלים" :
                              undefined
                            }
                            options={[
                              { value: "advisor", label: "יועץ" },
                              { value: "manager", label: "מנהל" },
                              ...((myRole === "owner" || u.role === "owner") ? [{ value: "owner", label: "בעלים" }] : []),
                            ]}
                          />
                        </td>
                        )}
                        {isUserColVisible("full_name") && (
                        <td className="px-5 py-3 whitespace-nowrap">
                          {editingUser?.id === u.id ? (
                            <div className="flex items-center gap-2">
                              <label htmlFor={`edit-name-${u.id}`} className="sr-only">שם מלא</label>
                              <input id={`edit-name-${u.id}`} autoFocus className="input-field text-sm"
                                value={editingUserName}
                                onChange={e => setEditingUserName(e.target.value)}
                                onKeyDown={e => { if (e.key === "Enter") saveEditUser(); if (e.key === "Escape") setEditingUser(null); }}
                              />
                              <button onClick={saveEditUser} disabled={savingUser} className="btn-blue text-xs px-3 py-1.5 flex-shrink-0">
                                {savingUser ? "..." : "שמור"}
                              </button>
                              <button onClick={() => setEditingUser(null)} className="btn-ghost text-xs px-3 py-1.5 flex-shrink-0">ביטול</button>
                            </div>
                          ) : (
                            <span className="text-slate-900">{u.full_name || "—"}</span>
                          )}
                        </td>
                        )}
                        {isUserColVisible("email") && (
                        <td className="px-5 py-3 text-slate-600 whitespace-nowrap" dir="ltr">{u.email}</td>
                        )}
                        {isUserColVisible("work_phone") && (
                        <td className="px-5 py-3 whitespace-nowrap" dir="ltr">
                          {phoneEditingIds.has(u.id) ? (
                            <>
                              <label htmlFor={`phone-${u.id}`} className="sr-only">טלפון עבודה {u.full_name || u.email}</label>
                              <input id={`phone-${u.id}`} autoFocus type="tel" inputMode="numeric" dir="ltr"
                                className={`input-field text-sm w-32 ${phoneErrors[u.id] ? "border-red-400" : ""}`}
                                value={phoneDrafts[u.id] !== undefined ? phoneDrafts[u.id] : (u.work_phone || "")}
                                maxLength={10}
                                onChange={e => setPhoneDrafts(p => ({ ...p, [u.id]: e.target.value.replace(/\D/g, "").slice(0, 10) }))}
                                onBlur={() => saveUserPhone(u)}
                                onKeyDown={e => { if (e.key === "Enter") e.target.blur(); if (e.key === "Escape") cancelEditPhone(u); }}
                              />
                              {phoneErrors[u.id] && (
                                <p role="alert" className="text-xs text-red-500 mt-1 whitespace-normal">{phoneErrors[u.id]}</p>
                              )}
                            </>
                          ) : u.work_phone ? (
                            <button type="button" onClick={() => startEditPhone(u)}
                              className="text-slate-900 bg-transparent border-0 p-0 m-0 cursor-pointer hover:text-blue-600">
                              {formatWorkPhone(u.work_phone)}
                            </button>
                          ) : (
                            <div className="flex justify-center">
                              <button
                                type="button"
                                onClick={() => startEditPhone(u)}
                                aria-label={`הוסף טלפון עבודה: ${u.full_name || u.email}`}
                                className="w-7 h-7 flex items-center justify-center rounded-lg border border-dashed border-slate-300 text-slate-400 hover:text-blue-600 hover:border-blue-400 hover:bg-blue-50 transition-colors"
                              >
                                <span aria-hidden="true" className="text-base leading-none">+</span>
                              </button>
                            </div>
                          )}
                        </td>
                        )}
                        {isUserColVisible("control_domains") && (
                        <td className="px-5 py-3">
                          <MultiSelectChips compact plainTrigger checkIcon options={DOMAIN_OPTIONS}
                            className={(u.control_domains || []).length === 0 ? "flex justify-center" : ""}
                            selected={u.control_domains || []}
                            onChange={() => {}}
                            deferChanges
                            placeholder="בחר תחומים"
                            emptyIcon
                            title={`תחומי ידע - ${u.full_name || u.email}`}
                            levels levelOptions={DOMAIN_LEVEL_OPTIONS}
                            levelValues={u.control_domain_levels || {}}
                            onLevelChange={() => {}}
                            onConfirm={(finalDomains, finalLevels) => saveUserDomainsAndLevels(u, finalDomains, finalLevels)}
                            onCancel={() => {}} />
                        </td>
                        )}
                        {isUserColVisible("birth_date") && (
                        <td className="px-5 py-3 whitespace-nowrap" dir="ltr">
                          {birthEditingIds.has(u.id) ? (
                            <>
                              <label htmlFor={`birth-${u.id}`} className="sr-only">תאריך לידה {u.full_name || u.email}</label>
                              {/* A picked/typed date saves at once; a cleared field saves on blur (null),
                                  anything else just leaves edit mode. */}
                              <DateField id={`birth-${u.id}`} autoFocus
                                className="input-field text-sm w-40"
                                value={u.birth_date || ""}
                                min="1900-01-01"
                                max={new Date().toISOString().slice(0, 10)}
                                onChange={v => { birthClearedRef.current[u.id] = !v; if (v) saveUserBirthDate(u, v); }}
                                onBlur={() => {
                                  if (birthClearedRef.current[u.id]) { delete birthClearedRef.current[u.id]; saveUserBirthDate(u, ""); }
                                  else cancelEditBirthDate(u);
                                }}
                                onKeyDown={e => {
                                  if (e.key === "Enter") e.target.blur();
                                  if (e.key === "Escape") { delete birthClearedRef.current[u.id]; cancelEditBirthDate(u); }
                                }}
                              />
                            </>
                          ) : u.birth_date ? (
                            <button type="button" onClick={() => startEditBirthDate(u)}
                              className="text-slate-900 bg-transparent border-0 p-0 m-0 cursor-pointer hover:text-blue-600">
                              {formatBirthDate(u.birth_date)}
                            </button>
                          ) : (
                            <div className="flex justify-center">
                              <button
                                type="button"
                                onClick={() => startEditBirthDate(u)}
                                aria-label={`הוסף תאריך לידה: ${u.full_name || u.email}`}
                                className="w-7 h-7 flex items-center justify-center rounded-lg border border-dashed border-slate-300 text-slate-400 hover:text-blue-600 hover:border-blue-400 hover:bg-blue-50 transition-colors"
                              >
                                <span aria-hidden="true" className="text-base leading-none">+</span>
                              </button>
                            </div>
                          )}
                        </td>
                        )}
                        {isUserColVisible("overrides") && (
                        <td className="px-5 py-3 whitespace-nowrap">
                          <div className="flex items-center justify-center">
                            {u.role !== "owner" &&
                              !(myRole === "manager" && u.id === myUserId) &&
                              (myRole !== "manager" || u.role !== "manager" || canManageManagerPermissions) && (
                              <button onClick={() => openOverridePanel(u)}
                                aria-label={`הרשאות אישיות: ${u.full_name || u.email}`}
                                className="relative w-7 h-7 flex items-center justify-center rounded-lg border border-dashed border-slate-300 text-slate-400 hover:text-blue-600 hover:border-blue-400 hover:bg-blue-50 transition-colors">
                                <span aria-hidden="true" className="text-base leading-none">+</span>
                                {overrideCounts[u.id] > 0 && (
                                  <span className="absolute -top-1.5 -right-1.5 inline-flex items-center justify-center w-4 h-4 text-[10px] font-bold bg-blue-500 text-white rounded-full leading-none">
                                    {overrideCounts[u.id]}
                                  </span>
                                )}
                              </button>
                            )}
                          </div>
                        </td>
                        )}
                        {voicenterEnabled && isUserColVisible("voicenter") && (() => {
                          const takenByOthers = new Set(
                            voicenterMappings.filter(m => m.advisor_id !== u.id).map(m => m.representative_code)
                          );
                          const availableReps = voicenterKnownReps.filter(r => !takenByOthers.has(r.representative_code));
                          return (
                            <td className="px-5 py-3">
                              <MultiSelectChips compact plainTrigger stackedTrigger
                                options={availableReps.map(r => ({ value: r.representative_code, label: r.representative_name || r.representative_code }))}
                                className={voicenterMappings.filter(m => m.advisor_id === u.id).length === 0 ? "flex justify-center" : ""}
                                selected={voicenterMappings.filter(m => m.advisor_id === u.id).map(m => m.representative_code)}
                                onChange={codes => saveUserVoicenterMapping(u, codes)}
                                placeholder="בחר קו/נציג"
                                emptyIcon />
                            </td>
                          );
                        })()}
                        {isUserColVisible("gefen_support_count") && (
                          <td className="px-5 py-3 text-center whitespace-nowrap text-slate-600">
                            {u.gefen_support_count ?? 0}
                          </td>
                        )}
                        {isUserColVisible("current_support_count") && (
                          <td className="px-5 py-3 text-center whitespace-nowrap text-slate-600">
                            {u.current_support_count ?? 0}
                          </td>
                        )}
                        {isUserColVisible("district_support_count") && (
                          <td className="px-5 py-3 text-center whitespace-nowrap text-slate-600">
                            {u.district_support_count ?? 0}
                          </td>
                        )}
                        {isUserColVisible("status") && (
                        <td className={`px-5 py-3 whitespace-nowrap relative ${(myRole === "owner" || canDeleteUsers) ? "pl-9" : ""}`}>
                          <span className="text-slate-600">
                            {u.status === "pending" ? "ממתין לאישור" : "פעיל"}
                          </span>
                          {(myRole === "owner" || canDeleteUsers) && (
                            <div className="absolute left-2 top-1/2 -translate-y-1/2">
                              <UserActionsMenu
                                open={openActionsMenu === u.id}
                                onToggle={() => setOpenActionsMenu(openActionsMenu === u.id ? null : u.id)}
                                onClose={() => setOpenActionsMenu(null)}
                                ariaLabel={`פעולות נוספות: ${u.full_name || u.email}`}
                                showResend={u.status === "pending"}
                                resending={resendingUserId === u.id}
                                resendResult={resendMsg?.id === u.id ? (resendMsg.ok ? "ok" : "error") : null}
                                onResend={() => resendInvite(u)}
                                showMfaReset={myRole === "owner" && !!u.mfa_enabled}
                                resettingMfa={resettingMfaUserId === u.id}
                                onResetMfa={() => { setOpenActionsMenu(null); resetUserMfa(u); }}
                                onDelete={() => { setOpenActionsMenu(null); handleDeleteButtonClick(u); }}
                              />
                            </div>
                          )}
                        </td>
                        )}
                      </tr>
                    ))}
                    {displayUsers.length === 0 && !loadingUsers && (
                      <tr>
                        <td colSpan={9} className="text-sm text-slate-400 p-8 text-center">
                          אין משתמשים תואמים לסינון הנוכחי
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
                </div>
              </div>

            </div>
          )}

          {/* Billing Tab */}
          {activeTab === "billing" && (
            <div>
              {loadingUsers && billingMonths.length === 0 ? (
                <div role="status" aria-label="טוען נתוני חיובים" className="flex justify-center py-16">
                  <div aria-hidden="true" className="spinner w-8 h-8" />
                </div>
              ) : (
                <>
                  {/* Month sub-tabs */}
                  <div className="flex gap-1 border-b border-slate-200 mb-6 overflow-x-auto" role="tablist" aria-label="בחירת חודש חיוב">
                    {billingMonths.map(({ key, label }) => (
                      <button
                        key={key}
                        role="tab"
                        aria-selected={activeBillingMonth === key}
                        onClick={() => setBillingMonthTab(key)}
                        className={`px-4 py-2.5 text-sm font-medium whitespace-nowrap border-b-2 -mb-px transition-all ${
                          activeBillingMonth === key
                            ? "border-blue-600 text-blue-600 font-semibold"
                            : "border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>

                  {/* Month content */}
                  {activeBillingMonth && (
                    <div className="glass-card rounded-2xl overflow-hidden">
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="border-b border-slate-100">
                            <th scope="col" className="text-right px-5 py-3 text-slate-500 font-medium">תקופת חיוב</th>
                            <th scope="col" className="text-right px-5 py-3 text-slate-500 font-medium">מספר בתי ספר</th>
                            <th scope="col" className="text-right px-5 py-3 text-slate-500 font-medium">חיוב</th>
                            <th scope="col" className="text-right px-5 py-3 text-slate-500 font-medium">אמצעי תשלום</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const found = billingMonths.find(m => m.key === activeBillingMonth);
                            const data = billingData[activeBillingMonth];
                            return (
                              <tr className="border-b border-slate-50">
                                <td className="px-5 py-4 text-slate-700 font-medium">{found?.label ?? activeBillingMonth}</td>
                                <td className="px-5 py-4 text-slate-400">{data?.school_count != null ? data.school_count : "—"}</td>
                                <td className="px-5 py-4 text-slate-400">{data?.billing_amount != null ? `₪${data.billing_amount.toLocaleString("he-IL")}` : "—"}</td>
                                <td className="px-5 py-4 text-slate-400">{data?.payment_method ?? "—"}</td>
                              </tr>
                            );
                          })()}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {activeTab === "settings" && showSettingsTab && <OrgSettingsTab guardRef={settingsGuardRef} />}

          {/* Tasks Tab */}
          {activeTab === "connections" && (
            <AdminConnectionsTab users={users} loadingUsers={loadingUsers} loadUsers={loadUsers} />
          )}

          {activeTab === "tasks" && (
            <AdminTasksTab guardRef={settingsGuardRef} />
          )}

          {/* Meetings Tab */}
          {activeTab === "meetings" && (
            <AdminMeetingsTab
              ref={adminMeetingsRef}
              users={users}
              loadingUsers={loadingUsers}
              loadUsers={loadUsers}
              canDeleteMeetings={canDeleteMeetings}
              onIncompleteChange={setMeetingsGuardActive}
              myUserId={myUserId}
              myRole={myRole}
              canEditAutomations={myRole === "owner" || (myRole === "manager" && permDefaults?.can_edit_meeting_automations?.manager === true)}
            />
          )}

          {/* Attendance Tab */}
          {activeTab === "attendance" && showAttendanceTab && (
            <AdminAttendanceTab users={users} loadingUsers={loadingUsers} loadUsers={loadUsers} />
          )}

          {/* Calls Tab */}
          {activeTab === "calls" && showCallsTab && (
            <AdminCallsTab users={users} />
          )}

          {/* Performance Tab */}
          {activeTab === "performance" && showPerformanceTab && (
            <AdminPerformanceTab users={users} loadingUsers={loadingUsers} loadUsers={loadUsers} />
          )}

          {/* Collection Tab */}
          {activeTab === "collection" && showCollectionTab && (
            <AdminCollectionTab />
          )}

          {/* Integrations Tab */}
          {activeTab === "integrations" && showIntegrationsTab && (
            <AdminIntegrationsTab />
          )}

          {/* Permissions Tab */}
          {activeTab === "permissions" && (
            <div>
              {permError && <div role="alert" className="mb-4 text-sm text-red-600 bg-red-50 border border-red-200 rounded-xl px-4 py-3">{permError}</div>}
              {permLoading ? (
                <div role="status" aria-label="טוען הרשאות" className="flex justify-center py-16">
                  <div aria-hidden="true" className="spinner w-8 h-8" />
                </div>
              ) : permDefaults && (() => {
                function PermToggle({ role, perm, data }) {
                  const key = `${role}_${perm}`;
                  const saving = permSaving[key];
                  const deleteBlocked = perm === "can_delete_schools" && role === "manager" && !permDefaults.can_edit_school_directly?.[role];
                  const requestBlocked = perm === "can_request_school_update" && permDefaults.can_edit_school_directly?.[role] === true;
                  const advisorNA = role === "advisor" && ADVISOR_NA_PERMS.has(perm);
                  const noPermEdit = myRole === "manager" && !canManagePermissions;
                  const editBlocked = deleteBlocked;
                  const allowed = editBlocked ? false : data[role];
                  const disabled = saving || editBlocked || noPermEdit;
                  if (requestBlocked || advisorNA) {
                    return <span className="text-xs text-slate-400 italic">לא רלוונטי</span>;
                  }
                  return (
                    <div
                      role="group"
                      aria-label={data.label}
                      title={deleteBlocked ? "לא ניתן להפעיל מחיקה כאשר עריכה ישירה מכובה" : undefined}
                      className={`inline-flex rounded-lg border border-slate-200 overflow-hidden text-xs font-semibold flex-shrink-0 ${disabled ? "opacity-50 pointer-events-none" : ""}`}
                      style={{ direction: "ltr" }}
                    >
                      <button
                        onClick={() => !disabled && allowed && savePermDefault(role, perm, false)}
                        aria-pressed={!allowed}
                        className={`px-3 py-1.5 transition-colors focus:outline-none ${!allowed ? "bg-red-100 text-red-700" : "bg-white text-slate-400 hover:bg-slate-50"}`}
                      >לא</button>
                      <button
                        onClick={() => !disabled && !allowed && savePermDefault(role, perm, true)}
                        aria-pressed={allowed}
                        className={`px-3 py-1.5 border-r border-slate-200 transition-colors focus:outline-none ${allowed ? "bg-green-500 text-white" : "bg-white text-slate-400 hover:bg-slate-50"}`}
                      >כן</button>
                    </div>
                  );
                }


                const colCount = myRole === "owner" ? 3 : 2;
                return (
                  <div className="glass-card rounded-2xl overflow-hidden">
                    <table className="w-full text-sm">
                      <thead>
                        <tr style={{ backgroundColor: "#1e3a5f" }}>
                          <th scope="col" className="text-right px-5 py-3 font-semibold text-white w-full">הרשאה</th>
                          {myRole === "owner" && (
                            <th scope="col" className="px-5 py-3 font-semibold text-white whitespace-nowrap text-center">מנהל</th>
                          )}
                          <th scope="col" className="px-5 py-3 font-semibold text-white whitespace-nowrap text-center">יועץ</th>
                        </tr>
                      </thead>
                      <tbody>
                        {PERM_GROUPS.filter(g => !(myRole === "manager" && g.ownerOnly)).map(group => (
                          <Fragment key={group.label}>
                            <tr>
                              <td colSpan={colCount} className="px-5 pt-6 pb-1.5">
                                <span className="font-bold text-slate-700 border-b border-slate-200 pb-1 block" style={{ fontSize: "1.4em" }}>{group.label}</span>
                              </td>
                            </tr>
                            {group.perms.map(perm => {
                              const data = permDefaults[perm];
                              if (!data) return null;
                              return (
                                <tr key={perm} className="border-b border-slate-100 hover:bg-slate-50/50">
                                  <td className="px-5 py-3 text-slate-700">
                                    {data.label}
                                    {PERM_NOTES[perm] && <p className="text-xs text-slate-500 mt-0.5">{PERM_NOTES[perm]}</p>}
                                  </td>
                                  {myRole === "owner" && (
                                    <td className="px-5 py-3 text-center">
                                      {group.managerNA?.has(perm)
                                        ? <span className="text-xs text-slate-400 italic">לא רלוונטי</span>
                                        : <PermToggle role="manager" perm={perm} data={data} />
                                      }
                                    </td>
                                  )}
                                  <td className="px-5 py-3 text-center">
                                    {group.advisorNA.has(perm)
                                      ? <span className="text-xs text-slate-400 italic">לא רלוונטי</span>
                                      : <PermToggle role="advisor" perm={perm} data={data} />
                                    }
                                  </td>
                                </tr>
                              );
                            })}
                          </Fragment>
                        ))}
                      </tbody>
                    </table>
                  </div>
                );
              })()}
            </div>
          )}
        </div>
      </div>

      {importMappingData && (
        <ImportMappingModal
          headers={importMappingData.headers}
          previewRow={importMappingData.previewRow}
          totalRows={importMappingData.dataRows.length}
          fieldConfig={IMPORT_FIELD_CONFIG}
          confirmLabel={`ייבא ${importMappingData.dataRows.length} בתי ספר`}
          directoryFill
          initialMapping={importMappingData.initialMapping}
          initialFill={importMappingData.initialFill}
          initialFixed={importMappingData.initialFixed}
          layout={IMPORT_LAYOUT}
          fixedUsers={users}
          onConfirm={confirmImport}
          onBack={() => { setImportMappingData(null); setAddMethodOpen(true); }}
          onCancel={() => setImportMappingData(null)}
        />
      )}
      {importPlan && (
        <SchoolImportProblemsModal
          rows={importPlan.rows}
          users={users}
          requiredTypesFor={(svc, status) => (status === "active" ? activeServiceTypes(svc) : [])}
          slotsFor={importRowSlots}
          onCommit={commitSchoolImport}
          onBack={lastImportMapping ? () => {
            setImportPlan(null);
            setImportMappingData({ ...lastImportMapping.data, initialMapping: lastImportMapping.mapping, initialFill: lastImportMapping.fillFromDirectory, initialFixed: lastImportMapping.fixed });
          } : undefined}
          onClose={() => setImportPlan(null)}
        />
      )}
      {userImportMappingData && (
        <ImportMappingModal
          headers={userImportMappingData.headers}
          previewRow={userImportMappingData.previewRow}
          totalRows={userImportMappingData.dataRows.length}
          fieldConfig={USER_IMPORT_FIELD_CONFIG}
          confirmLabel={`הזמן ${userImportMappingData.dataRows.length} משתמשים`}
          onConfirm={confirmUserImport}
          onCancel={() => setUserImportMappingData(null)}
        />
      )}
      {showDeleteConfirm && editingSchool && (
        <DeleteConfirmModal
          title="מחיקת בית ספר"
          subtitle={editingSchool.name}
          message="בית הספר יוסר מרשימת הלקוחות. הפגישות והנתונים שלו לא נמחקים: הוא יחזור למאגר בתי הספר (או לסל המחזור, אם אינו במאגר), ואפשר להחזיר אותו."
          onConfirm={handleDeleteConfirmed}
          onCancel={() => setShowDeleteConfirm(false)}
          confirming={deletingSchool}
        />
      )}
      {removedInfo && <SchoolRemovedModal {...removedInfo} onClose={() => setRemovedInfo(null)} />}
      {restoreSuccessSchoolName && (
        <RestoreSuccessModal
          schoolName={restoreSuccessSchoolName}
          onClose={() => setRestoreSuccessSchoolName(null)}
        />
      )}
      {userToDelete && (
        <DeleteConfirmModal
          title="מחיקת משתמש"
          subtitle={userToDelete.full_name || userToDelete.email}
          message="מחיקת המשתמש תסיר את גישתו למערכת לצמיתות."
          error={userDeleteError}
          onConfirm={handleDeleteUser}
          onCancel={() => { setUserToDelete(null); setUserDeleteError(""); }}
          confirming={confirmingUserDelete}
        />
      )}
      {userMeetingsConflict && (
        <UserMeetingsConflictModal
          targetUser={userMeetingsConflict.user}
          meetings={userMeetingsConflict.meetings}
          otherUsers={users.filter(u => u.id !== userMeetingsConflict.user.id)}
          onClose={() => setUserMeetingsConflict(null)}
          onResolved={() => {
            const u = userMeetingsConflict.user;
            setUserMeetingsConflict(null);
            checkSoleSchoolsThenDelete(u);
          }}
        />
      )}
      {userSchoolsConflict && (
        <UserSchoolsConflictModal
          targetUser={userSchoolsConflict.user}
          schools={userSchoolsConflict.schools}
          otherUsers={users.filter(u => u.id !== userSchoolsConflict.user.id)}
          onClose={() => setUserSchoolsConflict(null)}
          onResolved={() => {
            const u = userSchoolsConflict.user;
            setUserSchoolsConflict(null);
            setUserToDelete(u);
          }}
        />
      )}
      {showSchoolNotesModalFor && (
        <SchoolNotesModal
          schoolId={showSchoolNotesModalFor.schoolId}
          currentUser={{ id: myUserId, role: myRole, full_name: myFullName }}
          focusQuarter={showSchoolNotesModalFor.quarter}
          onClose={() => setShowSchoolNotesModalFor(null)}
        />
      )}
      {blocker.state === "blocked" && meetingsGuardActive && (
        <MeetingNavigationGuardModal
          missingFields={adminMeetingsRef.current?.getMissingFields?.() || []}
          busy={meetingGuardBusy}
          onStay={() => blocker.reset?.()}
          onSaveAndLeave={() => blocker.proceed?.()}
          onDiscardAndLeave={async () => {
            setMeetingGuardBusy(true);
            await adminMeetingsRef.current?.discardIncompleteMeetings?.();
            setMeetingGuardBusy(false);
            blocker.proceed?.();
          }}
        />
      )}
      {blocker.state === "blocked" && !meetingsGuardActive && (
        <UnsavedChangesModal
          onSave={handleSaveAndProceed}
          onDiscard={handleDiscardAndProceed}
          onCancel={() => blocker.reset?.()}
          saving={blockSaving || settingsSaving}
        />
      )}

      {pendingTab && (
        <UnsavedChangesModal
          saving={settingsSaving}
          onSave={async () => {
            setSettingsSaving(true);
            const ok = await settingsGuardRef.current?.save();
            setSettingsSaving(false);
            if (ok) setActiveTab(pendingTab);
            setPendingTab(null);
          }}
          onDiscard={() => { settingsGuardRef.current?.discard(); setActiveTab(pendingTab); setPendingTab(null); }}
          onCancel={() => setPendingTab(null)}
        />
      )}

      {/* Per-user permissions override modal */}
      {overrideUser && permDefaults && (
        <UserPermissionsModal
          user={overrideUser}
          permDefaults={permDefaults}
          overrides={overrides}
          loading={overrideLoading}
          saving={overrideSaving}
          onSave={saveOverride}
          onClose={() => setOverrideUser(null)}
          viewerIsOwner={myRole === "owner"}
        />
      )}

      {roleChangeConfirm && (
        <RoleChangeConfirmModal
          userName={roleChangeConfirm.userName}
          oldRole={roleChangeConfirm.oldRole}
          newRole={roleChangeConfirm.newRole}
          onConfirm={confirmRoleChange}
          onCancel={() => setRoleChangeConfirm(null)}
        />
      )}

      {showAgentWidget && (
        <AgentChatWidget
          activeTab={activeTab}
          setAdminColumnFilters={setAdminFiltersFromAgent}
          setAdminSearchQuery={setAdminSearchQuery}
          setAdminSortKey={setAdminSortKeyFromAgent}
          setAdminSortDir={setAdminSortDirFromAgent}
          adminMeetingsRef={adminMeetingsRef}
          onNavigateToTab={setActiveTab}
        />
      )}
    </div>
  );
}

