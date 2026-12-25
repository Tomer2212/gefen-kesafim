import { useEffect, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import TaskDateTimeInput from "./TaskDateTimeInput";
import DirectStyleDateInput from "./DirectStyleDateInput";
import FieldPickerButton from "./FieldPickerButton";
import { formatDateDMY, STAGE_SCOPE_OPTIONS } from "./taskShared";
import { MEETING_STATUS_OPTIONS, MEETING_TYPE_OPTIONS } from "../meetings/constants";
import { ACADEMIC_YEARS, DEFAULT_ACADEMIC_YEAR } from "../../constants/academicYears";
import EfficientCalendarFields, { isEfficientCalendarComplete } from "../meetings/EfficientCalendarFields";

// Only scheduled/completed meetings are ever fetched for condition-matching at all (see
// backend/task_logic.py's _fetch_schools_and_meetings, which pre-filters at the query level for
// BOTH audience-filtering and success-tracking) — cancelled/postponed/other meetings never
// reach this evaluation regardless of what a condition asks for. Restricting the dropdown to
// just these two avoids offering options that could never actually match anything.
const MEETING_CONDITION_STATUS_OPTIONS = MEETING_STATUS_OPTIONS.filter(s => s.value === "scheduled" || s.value === "completed");

let meetingDateSegmentIdCounter = 0;
function newMeetingDateSegment() {
  meetingDateSegmentIdCounter += 1;
  return { localId: meetingDateSegmentIdCounter, date_from: "", date_to: "" };
}
export const MAX_MEETING_DATE_SEGMENTS = 10;

function meetingSegmentsOverlap(a, b) {
  return !!(a.date_from && a.date_to && b.date_from && b.date_to && a.date_from <= b.date_to && b.date_from <= a.date_to);
}

const EMPTY_MEETING_CONDITION = {
  // date_from/date_to: used by the generic "meeting" audience-filter condition (lines ~612+
  // below, "יש פגישה/אין פגישה" — a single-range existence check, unrelated to scheduling).
  // date_segments: used by the "אילו פגישות יש לקבוע?" scheduling-requirement card
  // (forceMeetingNegateFalse block below) — up to 10 OR'd date ranges to offer the school.
  type: "meeting", meeting_service_type: "", status: "", meeting_type: "", date_from: "", date_to: "",
  date_segments: [newMeetingDateSegment()], negate: false,
  // Round-5 "אילו פגישות צריך לקבוע?" metadata — ignored entirely by success-condition
  // evaluation (_eval_meeting_condition/_resolve_condition only read the fields above), used
  // only by the booking-link generator when this condition lives inside a meeting-scheduling
  // task's success_criteria. Harmless extra keys in every other context.
  advisor_mode: "default", advisor_ids: [], duration_mode: "default", duration_minutes: null,
  participant_roles: [],
  // Round 8: 'tichon' | 'chativa' | 'both' — which principal(s) to invite for a six-year
  // school's "מנהל/ת" participant. Mandatory whenever meeting_service_type != "current" and
  // "principal" is a chosen participant_role (see isMeetingRequirementComplete below) —
  // "שוטף" is school-wide and never stage-dependent, so it's never asked there.
  stage_scope: null,
  // "התאמה אישית" — {school_id: scope} exceptions only; every six-year school without an entry
  // gets stage_scope above, which is why stage_scope stays mandatory even when this is filled.
  stage_scope_by_school: null,
  // Required yes/no — whether the school may re-search with a narrower time window on the
  // public booking page ("אפשרויות נוספות"). null (unanswered) until explicitly set; see
  // isMeetingRequirementComplete below.
  allow_time_range_search: null,
  // "יומן יעיל" (backend/slot_policy.py) — required, no default: the shortest free window to
  // keep in the advisor's calendar (0 = no limit) and the start-time grid (30/60 minutes).
  min_free_window_minutes: null,
  start_grid_minutes: null,
  // Required yes/no — whether a school that already has a matching scheduled meeting should
  // still be asked to book an ADDITIONAL one through this requirement, instead of the
  // requirement being auto-satisfied by the pre-existing meeting. null (unanswered) until
  // explicitly set; see isMeetingRequirementComplete below.
  require_additional_meeting: null,
  // Which academic year(s) the secretary will be asked to upload files for, once this
  // requirement's meeting is actually scheduled. Only meaningful when meeting_service_type
  // != "current"; null there. Mirrors DirectCoordinationRangeIn.requested_upload_years.
  requested_upload_years: [DEFAULT_ACADEMIC_YEAR],
  // "לפי סוג שירות בכרטיס" only — required there: "separate" | "combined".
  gefen_current_split: null,
};
// "גפן+שוטף" — one combined meeting: the school card's גפן and שוטף advisors together, for the
// sum of both card lengths (resolved per school on the backend, _build_meeting_ranges).
const MEETING_TYPE_PILLS = [
  { value: "gefen", label: "גפן" }, { value: "current", label: "שוטף" }, { value: "gefen_current", label: "גפן+שוטף" },
  { value: "district", label: "מחוז" }, { value: "takuma", label: "תקומה" },
  // Resolved per school from its card's service type (backend task_logic.expand_meeting_condition).
  { value: "by_service", label: "לפי סוג שירות בכרטיס בית ספר" },
];
export const BY_SERVICE = "by_service";
// "לפי סוג שירות" — what a גפן+שוטף school whose גפן and שוטף advisors differ is asked for.
export const GEFEN_CURRENT_SPLIT_OPTIONS = [
  { value: "separate", label: "פגישות נפרדות", hint: "פגישת גפן עם יועץ הגפן ופגישת שוטף עם יועץ השוטף, כל אחת במשך שלה" },
  { value: "combined", label: "פגישה אחת עם כלל היועצים", hint: "פגישת גפן+שוטף אחת עם שני היועצים, במשך המצטבר של שתיהן" },
];
const PARTICIPANT_ROLE_OPTIONS = [
  { value: "principal", label: "מנהל/ת" }, { value: "secretary", label: "מנהלנ/ית" }, { value: "finance_contact", label: "אחראי/ת כספים" },
  // Resolved per school to the card's meeting coordinator of this meeting type (and division) —
  // tasks_router._coordinator_participants. Its label names the type, like "יועץ מלווה [גפן]".
  { value: "meeting_coordinator", label: "מתאם פגישות", tooltip: "מי שמוגדר כמתאם הפגישות של סוג פגישה זה בכרטיס בית הספר" },
];
function participantRoleLabel(opt, serviceType) {
  if (opt.value !== "meeting_coordinator" || !serviceType) return opt.label;
  return `${opt.label} [${MEETING_SERVICE_TYPE_LABELS[serviceType]}]`;
}
// Generalized (meeting-coordinator redesign): secretary/finance_contact now split by division
// on a six-year school too (each via its own *_same_person flag), same as principal already
// did — so the חטיבה pills must show whenever ANY splittable role is selected, not principal
// only, or a manager could never express "only the תיכון secretary" for that participant.
export function needsStageScope(cond) {
  return cond.meeting_service_type && cond.meeting_service_type !== "current"
    && (cond.participant_source === "card"  // a school's card may name any of them
      || (cond.participant_roles || []).some(r => ["principal", "secretary", "finance_contact", "meeting_coordinator"].includes(r)));
}
// "משתתפים מצד בית הספר": "card" = each school's fixed participants from its work plan
// (tasks_router._effective_participant_roles), participant_roles = "עדיפות 2" for schools with none
// for the type; "roles" = the same roles everywhere. A condition saved before the choice existed has
// roles and no source = "roles".
export const PARTICIPANT_SOURCE_OPTIONS = [
  { value: "card", label: "לפי המשתתפים הקבועים בכרטיס בית הספר",
    hint: "כל בית ספר יוזמן לפי מי שהוגדר בתוכנית העבודה שלו לסוג הפגישה הזה" },
  { value: "roles", label: "אותם תפקידים לכל בתי הספר", hint: "בוחרים כאן תפקידים, והם יוזמנו מכל בית ספר" },
];
export function participantSource(cond) {
  return cond.participant_source || ((cond.participant_roles || []).length ? "roles" : null);
}
function ParticipantsQuestion({ cond, onChange, showErrors, labelClassName, legend }) {
  const source = participantSource(cond);
  const roles = cond.participant_roles || [];
  const missingSource = showErrors && !source;
  const missingRoles = showErrors && source && roles.length === 0;
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className={labelClassName}>{legend} <span className="text-red-600">(שדה חובה)</span></legend>
      <div className={`flex flex-wrap gap-2 ${missingSource ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
        {PARTICIPANT_SOURCE_OPTIONS.map(opt => (
          <button key={opt.value} type="button" aria-pressed={source === opt.value} title={opt.hint}
            onClick={() => onChange({ participant_source: opt.value })}
            className={`text-sm px-3 py-1.5 rounded-lg border transition-colors ${
              source === opt.value ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black text-black hover:bg-slate-50"}`}>
            {opt.label}
          </button>
        ))}
      </div>
      {source === "card" && (
        <p className="text-xs text-slate-600">
          כל בית ספר יוזמן לפי מי שהוגדר בתוכנית העבודה שלו (בכרטיס בית הספר) לסוג הפגישה הזה. לפני השליחה תוצג רשימה של בתי הספר שאין להם הגדרה.
        </p>
      )}
      {source && (
        <>
          <p className="text-xs font-medium text-black mt-1">
            {source === "card"
              ? <>עדיפות 2 — בבתי ספר שלא הוגדרו להם משתתפים קבועים לפגישה הזו, הזמן את:</>
              : "הזמן מכל בית ספר את:"}
          </p>
          <div className={`flex flex-wrap gap-2 ${missingRoles ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
            {PARTICIPANT_ROLE_OPTIONS.map(opt => {
              const checked = roles.includes(opt.value);
              return (
                <label key={opt.value} className="relative group flex items-center gap-1.5 text-sm border border-black rounded-lg px-2.5 py-1.5 cursor-pointer hover:bg-slate-50">
                  <input type="checkbox" checked={checked}
                    onChange={() => onChange({
                      participant_source: source,
                      participant_roles: checked ? roles.filter(r => r !== opt.value) : [...roles, opt.value],
                    })}
                    className="w-3.5 h-3.5 rounded accent-blue-600" />
                  <span>{participantRoleLabel(opt, cond.meeting_service_type)}</span>
                  {opt.tooltip && (
                    <span className="pointer-events-none absolute -top-7 right-0 opacity-0 group-hover:opacity-100 transition-opacity bg-amber-400 text-amber-950 text-[11px] font-medium px-2 py-1 rounded-md shadow-lg whitespace-nowrap z-10">
                      {opt.tooltip}
                    </span>
                  )}
                </label>
              );
            })}
          </div>
        </>
      )}
    </fieldset>
  );
}

// Up to 5 hours — a combined "גפן+שוטף" meeting is the sum of two lengths.
// The booking questions of a "פגישה" card that a round doesn't answer — who attends, extra times,
// "יומן יעיל". Shared by the full card below and the "צור משימה לסבב" window (TaskCreateWizard).
// labels: another wording of the questions ({participants, timeRange, minWindow, minWindowNote}).
export function MeetingBookingQuestions({ cond, onChange, idPrefix, showErrors = false, labelClassName = "text-xs font-medium text-black", labels = {} }) {
  return (
    <>
      <ParticipantsQuestion cond={cond} onChange={onChange} showErrors={showErrors} labelClassName={labelClassName}
        legend={labels.participants || "משתתפים מצד בית הספר"} />

      <fieldset className="flex flex-col gap-1.5">
        <legend className={labelClassName}>
          {labels.timeRange || "האם לאפשר לבית הספר אפשרויות נוספות לשעת הפגישה במקום השעה הפנויה המוקדמת ביותר?"} <span className="text-red-600">(שדה חובה)</span>
        </legend>
        <div className={`flex gap-2 ${showErrors && (cond.allow_time_range_search === null || cond.allow_time_range_search === undefined) ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
          {[{ value: true, label: "כן" }, { value: false, label: "לא" }].map(opt => (
            <button key={String(opt.value)} type="button"
              aria-pressed={cond.allow_time_range_search === opt.value}
              onClick={() => onChange({ allow_time_range_search: opt.value })}
              className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                cond.allow_time_range_search === opt.value
                  ? "bg-blue-600 border-blue-600 text-white font-semibold"
                  : "border-black text-black hover:bg-slate-50"
              }`}>
              {opt.label}
            </button>
          ))}
        </div>
      </fieldset>

      <EfficientCalendarFields
        idPrefix={idPrefix}
        minFreeWindow={cond.min_free_window_minutes}
        startGrid={cond.start_grid_minutes}
        onMinFreeWindowChange={v => onChange({ min_free_window_minutes: v })}
        onStartGridChange={v => onChange({ start_grid_minutes: v })}
        showErrors={showErrors}
        labelClassName={labelClassName}
        {...(labels.minWindow ? { minWindowLabel: labels.minWindow } : {})}
        minWindowNote={labels.minWindowNote || null}
      />
    </>
  );
}

export const DURATION_OPTIONS = Array.from({ length: (300 - 30) / 15 + 1 }, (_, i) => 30 + i * 15);
export function formatDuration(minutes) {
  if (minutes < 60) return `${minutes} דק'`;
  const hours = minutes / 60;
  return Number.isInteger(hours) ? `${hours} שעות` : `${Math.floor(hours)}:${String(minutes % 60).padStart(2, "0")} שעות`;
}

// (DirectStyleDateInput now lives in its own file — see ./DirectStyleDateInput.jsx — reused by
// PersonTaskCreateWizard.jsx's "תאריך יעד" field.)
const MEETING_SERVICE_TYPE_LABELS = { gefen: "גפן", current: "שוטף", gefen_current: "גפן+שוטף", district: "מחוז", takuma: "תקומה", by_service: "לפי סוג הפגישה" };
export function isMeetingDateSegmentsComplete(cond) {
  const segments = cond.date_segments || [];
  return segments.length > 0 && segments.every(s => s.date_from && s.date_to && s.date_from <= s.date_to);
}
// hasSixYearSchool: whether the task's currently-matched audience includes at least one
// six-year (sheshshnati) school — the חטיבה (תיכון/חט"ב/שניהם/נפרדות) question only means
// anything for such a school, so when the matched audience has none, the question is both
// hidden (see schoolsIncludeSixYear prop below) and no longer required to be answered. Defaults
// to true (= old behavior, always required when needsStageScope) for any caller that doesn't
// know/track this — currently only TaskCreateWizard.jsx does.
export function isMeetingRequirementComplete(cond, hasSixYearSchool = true) {
  return !!(
    cond.meeting_service_type && isMeetingDateSegmentsComplete(cond) && (cond.participant_roles || []).length > 0 &&
    !!participantSource(cond) &&
    (cond.meeting_service_type !== BY_SERVICE || cond.gefen_current_split) &&
    (!needsStageScope(cond) || !hasSixYearSchool || cond.stage_scope) &&
    cond.allow_time_range_search !== null && cond.allow_time_range_search !== undefined &&
    isEfficientCalendarComplete(cond.min_free_window_minutes, cond.start_grid_minutes) &&
    cond.require_additional_meeting !== null && cond.require_additional_meeting !== undefined
  );
}
const EMPTY_FIELD_CONDITION = { type: "field", field: "", op: "eq", value: "" };
// division_type is intentionally absent — which division(s) apply is inherently per-school (a
// six-year school has two), so it's auto-detected server-side rather than pre-chosen here (see
// task_logic._eval_goal_condition/_eval_control_letter_condition). budget_names defaults to a
// single pre-selected "גפן" pill since that's the overwhelmingly common case.
const EMPTY_GOAL_CONDITION = { type: "goal", goal_key: "", budget_names: ["גפן"], value: "" };
const EMPTY_CONTROL_LETTER_CONDITION = { type: "control_letter", field: "", op: "eq", value: "" };

// Which comparison operators make sense per field type — a free-text field can be "contains",
// but ">"/"<" on a closed dropdown or a boolean is meaningless. Bool fields get no operator UI
// at all (their value IS the whole condition — "yes"/"no").
const OPS_BY_TYPE = {
  // "contains" listed (and defaulted to, see EMPTY_FIELD_CONDITION/conditionForPickedKey) first —
  // with hundreds/thousands of schools, users rarely recall a free-text value's exact spelling.
  text: [{ value: "contains", label: "מכיל" }, { value: "eq", label: "שווה ל" }, { value: "ne", label: "שונה מ" }],
  select: [{ value: "eq", label: "שווה ל" }, { value: "ne", label: "שונה מ" }],
  number: [
    { value: "eq", label: "=" }, { value: "ne", label: "≠" }, { value: "gt", label: ">" },
    { value: "gte", label: "≥" }, { value: "lt", label: "<" }, { value: "lte", label: "≤" },
  ],
  bool: [],
};

// Same "yes"/"no"/"unset" values the backend uses, relabeled for the audience-filter context
// (goalValueContext="audience") — there the question is "does the school currently meet this
// goal", not "what value counts as success" (the default/success-metric wording, "כן"/"לא").
const GOAL_STATUS_LABELS = { yes: "עומד ביעד", no: "לא עומד ביעד", unset: "טרם הוגדר" };

function uniq(arr) {
  return [...new Set(arr.filter(v => v !== null && v !== undefined && v !== ""))].sort();
}

// A condition's `value` for a select-type field/goal is always a list going forward (multiple
// checked chips ORed together — see OPS_BY_TYPE's select comment), but conditions saved before
// this multi-select UI existed still carry a bare scalar string. Normalizing on read (rather
// than migrating stored data) means old conditions keep working and keep displaying correctly.
function toValueArray(value) {
  if (Array.isArray(value)) return value;
  return value ? [value] : [];
}

// Shared "pick any number of these" chip picker — the same visual/interaction pattern the
// "סוג תקציב" panel already used for goal conditions, now reused for every select-type field's
// value too (see the "field"/"control_letter"/"goal" branches below). Selecting several chips
// means "one of these" (OR) — there's no separate "יחס" (=/≠) concept for these fields anymore;
// the checked set of chips already says everything that needs saying.
// `heightClassName`: a fixed height (+ flex-centering) instead of the default padding-based
// sizing — padding alone doesn't reliably match a <select>'s native rendered height across
// browsers (its own intrinsic padding differs from a <button>'s), so callers that need exact
// parity with an adjacent <select> (e.g. the "יעד" condition's "מצב נוכחי" row) pass an
// explicit height like "h-[30px]" instead of relying on py-*.
export function MultiSelectChips({ options, selected, onChange, heightClassName = "py-1" }) {
  return (
    <div className="flex flex-wrap gap-1.5 mt-0.5">
      {(options || []).map(o => {
        const isSelected = (selected || []).includes(o.value);
        return (
          <button key={o.value} type="button" aria-pressed={isSelected}
            onClick={() => onChange(
              isSelected ? (selected || []).filter(v => v !== o.value) : [...(selected || []), o.value],
            )}
            className={`text-xs px-2.5 ${heightClassName} inline-flex items-center rounded-lg border transition-colors ${
              isSelected ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black text-black hover:bg-slate-50"
            }`}>
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

// select-type fields whose option list can be long (currently just the three typed-advisor
// fields — an org can have many advisors, unlike the short fixed lists every other select field
// uses MultiSelectChips for) get the searchable-dropdown treatment below instead of an
// always-visible wall of chip buttons.
const SEARCHABLE_SELECT_FIELDS = new Set(["advisor_gefen", "advisor_current", "advisor_district"]);

// Searchable dropdown multi-select — same pattern as DashboardPage.jsx's "סינון מתקדם" advisor
// filters (CheckboxFilterField there), except the trigger itself shows the picked names side by
// side as removable chips (not a "N נבחרו" summary) — clicking the trigger's empty space opens
// the panel with a live text search, a checkbox per option, and confirm/clear actions; clicking
// a chip's own × removes just that one, immediately, without opening the panel. Works with a
// plain array of raw values (not {value,label} objects) to match cond.value's existing shape.
function SearchableMultiSelect({ options, selected, onChange }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(selected || []);
  const [query, setQuery] = useState("");
  const containerRef = useRef(null);

  useEffect(() => {
    if (!open) { setDraft(selected || []); setQuery(""); }
  }, [selected, open]);

  useEffect(() => {
    if (!open) return;
    function handleOutside(e) {
      if (containerRef.current && !containerRef.current.contains(e.target)) setOpen(false);
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, [open]);

  function toggle(value) {
    setDraft(prev => prev.includes(value) ? prev.filter(v => v !== value) : [...prev, value]);
  }
  function confirm() { onChange(draft); setOpen(false); }
  function clear() { setDraft([]); }

  const labelByValue = Object.fromEntries((options || []).map(o => [o.value, o.label]));
  const filteredOptions = (options || []).filter(o =>
    !query.trim() || o.label.toLowerCase().includes(query.toLowerCase())
  );
  // "כולם" — selects/clears the FULL option list regardless of the current search filter, so
  // the common "בחר הכל ואז הסר יחיד/ים" flow (select everyone, then uncheck the one or two
  // exceptions) doesn't require clearing the search box first. Reflects `draft` (not `selected`)
  // so it stays in sync with in-progress checkbox clicks before "אישור" is pressed.
  const allValues = (options || []).map(o => o.value);
  const allSelected = allValues.length > 0 && allValues.every(v => draft.includes(v));
  function toggleAll() {
    setDraft(allSelected ? [] : allValues);
  }

  return (
    <div ref={containerRef} className="relative mt-0.5">
      <div
        role="button" tabIndex={0}
        onClick={() => { if (open) { setOpen(false); } else { setDraft(selected || []); setOpen(true); } }}
        onKeyDown={e => {
          if (e.key !== "Enter" && e.key !== " ") return;
          e.preventDefault();
          if (open) { setOpen(false); } else { setDraft(selected || []); setOpen(true); }
        }}
        aria-expanded={open} aria-haspopup="listbox"
        className="w-full min-h-[30px] flex flex-wrap items-center gap-1 text-xs border border-black rounded-lg px-2 py-1 bg-white text-right cursor-pointer"
      >
        {selected?.length > 0 ? selected.map(v => (
          <span key={v} className="inline-flex items-center gap-0.5 text-xs font-medium px-1.5 py-0.5 rounded-full"
            style={{ background: "rgba(0,112,243,0.08)", color: "#1d4ed8" }}>
            {labelByValue[v] || v}
            <button type="button" onClick={e => { e.stopPropagation(); onChange(selected.filter(x => x !== v)); }}
              className="hover:text-red-500 leading-none" aria-label={`הסר ${labelByValue[v] || v}`}>×</button>
          </span>
        )) : <span className="text-slate-400">בחר...</span>}
      </div>
      {open && (
        <div className="absolute z-40 right-0 left-0 top-full mt-1 border border-slate-200 rounded-xl bg-white shadow-xl">
          <div className="p-2 border-b border-slate-100">
            <input type="text" autoFocus value={query} onChange={e => setQuery(e.target.value)}
              placeholder="חיפוש..." aria-label="חיפוש יועץ"
              className="w-full text-xs border border-slate-200 rounded-lg px-3 py-1.5 outline-none focus:border-blue-400 bg-white" />
          </div>
          <label className="flex items-center gap-2.5 px-3 py-2 border-b border-slate-100 hover:bg-blue-50 cursor-pointer">
            <input type="checkbox" checked={allSelected} onChange={toggleAll}
              className="w-3.5 h-3.5 rounded accent-blue-600 flex-shrink-0" />
            <span className="text-xs font-semibold text-slate-700">כולם</span>
          </label>
          <div className="overflow-y-auto" style={{ maxHeight: 180 }} role="listbox" aria-multiselectable="true">
            {filteredOptions.length === 0 ? (
              <p className="text-xs text-slate-400 px-4 py-3 text-center">לא נמצאו תוצאות</p>
            ) : (
              filteredOptions.map(opt => (
                <label key={opt.value} className="flex items-center gap-2.5 px-3 py-2 hover:bg-blue-50 cursor-pointer">
                  <input type="checkbox" checked={draft.includes(opt.value)} onChange={() => toggle(opt.value)}
                    className="w-3.5 h-3.5 rounded accent-blue-600 flex-shrink-0" />
                  <span className="text-xs text-slate-700">{opt.label}</span>
                </label>
              ))
            )}
          </div>
          <div className="p-2 border-t border-slate-100 flex items-center gap-2">
            <button type="button" onClick={confirm} className="btn-blue text-xs px-4 py-1.5 rounded-lg">אישור</button>
            <button type="button" onClick={clear} className="text-xs text-slate-400 hover:text-slate-600 transition-colors px-2 py-1.5">נקה סינון</button>
          </div>
        </div>
      )}
    </div>
  );
}

// Single-value autocomplete for free-text school fields (symbol/city/authority/etc.) — opens on
// focus showing EVERY distinct value already on the school list (not just a capped handful), and
// typing narrows it live by substring; doesn't force a pick (useful for op="contains" or a value
// that doesn't exist yet). The list is row-virtualized (same @tanstack/react-virtual already used
// for data tables, see hooks/useRowVirtualizer.js) since a field like "עיר" can have hundreds of
// distinct values — mounting them all as real DOM would be slow to open and scroll.
const SUGGESTION_ROW_HEIGHT = 30;
function TypeaheadValueInput({ value, options, onChange }) {
  const [open, setOpen] = useState(false);
  const scrollRef = useRef(null);
  const suggestions = (options || [])
    .filter(o => !value || o.toLowerCase().includes(String(value).toLowerCase()));
  const virtualizer = useVirtualizer({
    count: suggestions.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => SUGGESTION_ROW_HEIGHT,
    overscan: 8,
  });
  const items = virtualizer.getVirtualItems();
  return (
    <div className="relative" onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
      <input
        value={value}
        onChange={e => { onChange(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
        autoComplete="off"
        className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white"
      />
      {open && suggestions.length > 0 && (
        <div
          ref={scrollRef}
          role="listbox"
          className="absolute z-30 right-0 left-0 mt-1 border border-black rounded-lg bg-white shadow-lg max-h-56 overflow-y-auto"
        >
          <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
            {items.map(vi => {
              const s = suggestions[vi.index];
              return (
                <button
                  key={vi.key}
                  type="button"
                  role="option"
                  aria-selected={s === value}
                  onMouseDown={e => { e.preventDefault(); onChange(s); setOpen(false); }}
                  style={{ position: "absolute", top: 0, right: 0, left: 0, height: `${vi.size}px`, transform: `translateY(${vi.start}px)` }}
                  className="w-full text-right px-3 py-1.5 text-xs text-slate-700 hover:bg-blue-50 truncate"
                >
                  {s}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

// "meeting" is no longer chosen via a type-selector — it's reached through the field-picker's
// "פגישות" category (see conditionForPickedKey) — so a freshly-added blank condition should
// default to a plain field condition whenever that's allowed at all, falling back to meeting
// only for the dedicated meeting-requirements block (allowedTypes=["meeting"] only).
function defaultConditionFor(allowedTypes) {
  return allowedTypes.includes("field") ? { ...EMPTY_FIELD_CONDITION } : { ...EMPTY_MEETING_CONDITION };
}

export function newConditionGroup(allowedTypes = ["meeting", "field"]) {
  return { conditions: [defaultConditionFor(allowedTypes)] };
}

// Extracted from TaskCreateWizard.jsx's original inline step-2 JSX (round-2 redesign) —
// reused in four places: general-path audience criteria (both types), general-path custom
// success criteria (both types), the meeting-fast-path's field-only audience filter
// (allowedTypes=["field"]), and the meeting-fast-path's "פגישות שצריך לקבוע" requirement list
// (allowedTypes=["meeting"], hideGroupChrome + forceMeetingNegateFalse — see those props below).
export default function ConditionGroupsEditor({
  groups, setGroups, fieldOptions, meetingTypes, allSchools, allowedTypes = ["meeting", "field"],
  goalOptions, divisionOptions, budgetNameOptions, controlLetterFields, goalValueOptions, orgUsers,
  hideGroupChrome = false, forceMeetingNegateFalse = false, addConditionLabel = "+ הוסף תנאי (וגם)",
  // {min, max} ISO — a round's dates, which its tasks' meeting dates can't go beyond.
  dateBounds = null,
  showValidationErrors = false, valueFieldLabel = "ערך", groupTitle = "קבוצת תנאים (וגם ביניהם)",
  // Optional extra class(es) for the bordered condition-group box (e.g. a "bg-slate-100" tint so
  // the fields box stands out from its surrounding panel). Empty by default — no visual change
  // for the other call sites.
  groupToneClassName = "",
  // When set, "+ הוסף קבוצת 'או'" seeds the new group with these conditions instead of a single
  // blank one — used by PersonTaskCreateWizard.jsx's "יועץ מלווה" audience filter, where every
  // alternative group needs the same client_status/service_type pair the first group starts
  // with (a bare group otherwise gives no hint that service_type is expected there too).
  defaultGroupConditions = null,
  // "success" (default) keeps the original "ערך מדד הצלחה"/כן-לא wording for a goal condition
  // used to define task success; "audience" is for the same condition type used to filter WHICH
  // schools a task applies to, where the question is "current status", not a success target.
  goalValueContext = "success",
  // Field conditions whose "X" removal button is hidden entirely — for a mandatory condition
  // (e.g. PersonTaskCreateWizard.jsx's "יועץ מלווה" audience filter, where client_status and
  // service_type are always required) that the caller pre-fills into every group via
  // defaultGroupConditions, so it should never be removable, in any group.
  nonRemovableFields = [],
  // Whether the task's currently-matched audience includes at least one six-year school — gates
  // the חטיבה (תיכון/חט"ב/שניהם/נפרדות) question on a "פגישה" card (see needsStageScope):
  // meaningless (and hidden) when no matched school is six-year. Defaults to true so every
  // caller except TaskCreateWizard.jsx's forceMeetingNegateFalse instance (the only one that
  // actually sets it) keeps the original always-shown-when-applicable behavior.
  schoolsIncludeSixYear = true,
  // The wizard's "התאמה אישית" button (leftmost in the חטיבה row). The modal itself is rendered
  // by TaskCreateWizard outside its dialog element, so this dialog's focus trap and Esc handling
  // don't also fire for it. countStageScopeOverrides(cond) = the button's counter.
  onCustomizeStageScope,
  countStageScopeOverrides,
}) {
  function updateCondition(gi, ci, patch) {
    setGroups(prev => prev.map((g, i) => i !== gi ? g : {
      ...g, conditions: g.conditions.map((c, j) => j !== ci ? c : { ...c, ...patch }),
    }));
  }
  // FieldPickerButton's checked keys carry a "goal:"/"control_letter:" prefix for those two
  // condition types (see FieldPickerButton's own comment) — plain field keys build a regular
  // {type:"field",...} condition as before. The user can check several at once: the first
  // picked key replaces the current row, every additional one is inserted right after it as a
  // new sibling AND condition, so one confirm can add a whole batch instead of repeating
  // "הוסף תנאי" per field.
  function conditionForPickedKey(key) {
    if (key.startsWith("goal:")) return { ...EMPTY_GOAL_CONDITION, goal_key: key.slice("goal:".length) };
    if (key.startsWith("control_letter:")) return { ...EMPTY_CONTROL_LETTER_CONDITION, field: key.slice("control_letter:".length) };
    if (key === "meeting:has") return { ...EMPTY_MEETING_CONDITION };
    // Free-text fields default to "contains" (see OPS_BY_TYPE comment) — everything else (select/
    // number/bool) keeps the previous "eq" default.
    const opt = (fieldOptions || []).find(f => f.field === key);
    return { type: "field", field: key, op: opt?.type === "text" ? "contains" : "eq", value: "" };
  }
  function handleFieldPick(gi, ci, keys) {
    if (!keys.length) return;
    setGroups(prev => prev.map((g, i) => {
      if (i !== gi) return g;
      const conditions = [...g.conditions];
      conditions[ci] = conditionForPickedKey(keys[0]);
      const extra = keys.slice(1).map(conditionForPickedKey);
      return { ...g, conditions: [...conditions.slice(0, ci + 1), ...extra, ...conditions.slice(ci + 1)] };
    }));
  }
  function addCondition(gi) {
    setGroups(prev => prev.map((g, i) => i !== gi ? g : { ...g, conditions: [...g.conditions, defaultConditionFor(allowedTypes)] }));
  }
  function removeCondition(gi, ci) {
    setGroups(prev => prev.map((g, i) => i !== gi ? g : { ...g, conditions: g.conditions.filter((_, j) => j !== ci) }));
  }
  function addGroup() {
    setGroups(prev => [
      ...prev,
      defaultGroupConditions ? { conditions: defaultGroupConditions.map(c => ({ ...c })) } : newConditionGroup(allowedTypes),
    ]);
  }
  function removeGroup(gi) {
    setGroups(prev => prev.filter((_, i) => i !== gi));
  }

  return (
    <div className="space-y-4">
      {groups.map((group, gi) => (
        <div key={gi}>
          {!hideGroupChrome && gi > 0 && (
            <div className="text-center text-xs font-bold text-blue-600 my-2">— או —</div>
          )}
          <div className={hideGroupChrome ? "space-y-2" : `border border-black rounded-xl p-3 space-y-2 ${groupToneClassName}`}>
            {!hideGroupChrome && (groupTitle || groups.length > 1) && (
              <div className="flex items-center justify-between">
                {groupTitle && <span className="text-xs font-semibold text-black">{groupTitle}</span>}
                {groups.length > 1 && (
                  <button onClick={() => removeGroup(gi)} className="text-xs text-red-600 hover:bg-red-50 rounded px-2 py-0.5">
                    הסר קבוצה
                  </button>
                )}
              </div>
            )}
            {group.conditions.map((cond, ci) => {
              const isMeetingCard = cond.type === "meeting" && forceMeetingNegateFalse;
              return (
              <div key={ci}>
                {!hideGroupChrome && ci > 0 && (
                  <div className="text-center text-xs font-bold text-blue-600 my-2">וגם</div>
                )}
                <div className={isMeetingCard ? "border border-black rounded-xl p-4 bg-white/60 space-y-3" : "border border-black rounded-lg p-2.5 bg-slate-100 space-y-2"}>
                <div className="flex items-center gap-2">
                  {isMeetingCard && <span className="text-sm font-semibold text-slate-700">פגישה {ci + 1}</span>}
                  {group.conditions.length > 1 && !(cond.type === "field" && nonRemovableFields.includes(cond.field)) && (
                    <button onClick={() => removeCondition(gi, ci)} aria-label={`הסרת פגישה ${ci + 1}`} className="text-slate-400 hover:text-red-500 mr-auto">
                      {isMeetingCard ? "✕" : (
                        <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                          <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                        </svg>
                      )}
                    </button>
                  )}
                </div>

                {cond.type === "meeting" && forceMeetingNegateFalse ? (
                  // "פגישות" card — same look as DirectCoordinationModal.jsx's "תיאום ישיר"
                  // (סוג פגישה pills, DD/MM/YY date fields, single-select duration) — plus one
                  // extra single-select, "יועץ מבצע", styled identically to "משך הפגישה" there.
                  // Both default to *that school's own* card values (advisor_gefen/current/
                  // district, meeting_duration_gefen/current/district) per meeting type,
                  // resolved per-school at send time in tasks_router._build_meeting_booking_link
                  // (the wizard doesn't know which school yet) — "ברירת מחדל" is a real option
                  // in the list, not a separate toggle. Participants are role-level (not named
                  // people) for the same reason.
                  <div className="flex flex-col gap-3">
                    {showValidationErrors && !isMeetingRequirementComplete(cond, schoolsIncludeSixYear) && (
                      <p role="alert" className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-2.5 py-1.5">
                        יש להשלים את כל השדות המסומנים באדום בפגישה זו לפני שממשיכים.
                      </p>
                    )}
                    <fieldset className="flex flex-col gap-1.5">
                      <legend className="text-xs font-medium text-black">סוג פגישה</legend>
                      <div className={`flex flex-wrap gap-2 ${showValidationErrors && !cond.meeting_service_type ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                        {MEETING_TYPE_PILLS.map(opt => (
                          <button key={opt.value} type="button"
                            aria-pressed={cond.meeting_service_type === opt.value}
                            onClick={() => updateCondition(gi, ci, opt.value === BY_SERVICE
                              ? { meeting_service_type: opt.value, advisor_mode: "default", advisor_ids: [], duration_mode: "default", duration_minutes: null }
                              : { meeting_service_type: opt.value })}
                            className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                              cond.meeting_service_type === opt.value
                                ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                : "border-black text-black hover:bg-slate-50"
                            }`}>
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </fieldset>

                    {cond.meeting_service_type === BY_SERVICE && (
                      <div className="flex flex-col gap-2 rounded-lg border border-blue-200 bg-blue-50/60 p-3">
                        <p className="text-[12px] text-slate-700">
                          כל בית ספר יתבקש לקבוע את הפגישה של סוג השירות שלו בכרטיס בית הספר (לשנת המשימה):
                          גפן ← פגישת גפן, שוטף ← פגישת שוטף, מחוז ← פגישת מחוז, תקומה ← פגישת תקומה (עם יועץ הגפן),
                          גפן+שוטף עם אותו יועץ ← פגישת גפן+שוטף אחת. היועץ ומשך הפגישה נלקחים מהכרטיס.
                        </p>
                        <fieldset className="flex flex-col gap-1.5">
                          <legend className="text-xs font-medium text-black">
                            בית ספר עם סוג שירות גפן+שוטף, שיש לו יועץ גפן ויועץ שוטף שונים — איך לקבוע? <span className="text-red-600">(שדה חובה)</span>
                          </legend>
                          <div className={`flex flex-wrap gap-2 ${showValidationErrors && !cond.gefen_current_split ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                            {GEFEN_CURRENT_SPLIT_OPTIONS.map(opt => (
                              <button key={opt.value} type="button"
                                aria-pressed={cond.gefen_current_split === opt.value}
                                onClick={() => updateCondition(gi, ci, { gefen_current_split: opt.value })}
                                className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                                  cond.gefen_current_split === opt.value
                                    ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                    : "border-black text-black bg-white hover:bg-slate-50"
                                }`}>
                                {opt.label}
                              </button>
                            ))}
                          </div>
                          {cond.gefen_current_split && (
                            <p className="text-[11px] text-slate-600">
                              {GEFEN_CURRENT_SPLIT_OPTIONS.find(o => o.value === cond.gefen_current_split)?.hint}
                            </p>
                          )}
                        </fieldset>
                      </div>
                    )}

                    {cond.use_field_days && (
                      <div className="flex items-start justify-between gap-2 rounded-lg border border-violet-200 bg-violet-50/60 p-2.5 text-[12px] text-violet-900">
                        <span>
                          פגישה פיזית בימי שטח: כל בית ספר יוכל לקבוע רק בימי השטח של היועץ שלו שבתוך טווח התאריכים (מוגדרים בדף הסבב), ומיקום הפגישה יהיה "פיזי".
                        </span>
                        <button type="button" onClick={() => updateCondition(gi, ci, { use_field_days: false })} className="text-violet-700 hover:underline whitespace-nowrap">בטל</button>
                      </div>
                    )}

                    <div className="flex flex-col gap-2">
                      {(cond.date_segments || []).map((seg, segIdx) => {
                        const segments = cond.date_segments || [];
                        function updateSegment(patch) {
                          updateCondition(gi, ci, {
                            date_segments: segments.map(s => s.localId === seg.localId ? { ...s, ...patch } : s),
                          });
                        }
                        function removeSegment() {
                          if (segments.length <= 1) return;
                          updateCondition(gi, ci, { date_segments: segments.filter(s => s.localId !== seg.localId) });
                        }
                        const orderInvalid = !!(seg.date_from && seg.date_to && seg.date_from > seg.date_to);
                        const overlappingWith = seg.date_from && seg.date_to && !orderInvalid
                          ? segments
                            .map((s, i) => ({ s, i }))
                            .filter(({ s, i }) => i !== segIdx && meetingSegmentsOverlap(seg, s))
                            .map(({ i }) => i + 1)
                          : [];
                        return (
                          <div key={seg.localId} className="flex flex-col gap-1">
                            {segIdx > 0 && (
                              <div className="relative group self-center">
                                <span className="text-xs font-bold text-blue-600 cursor-default">או</span>
                                <div className="pointer-events-none absolute bottom-full right-1/2 translate-x-1/2 mb-1 opacity-0 group-hover:opacity-100 transition-opacity bg-amber-400 text-amber-950 text-[11px] font-medium px-2.5 py-1.5 rounded-md shadow-lg whitespace-nowrap z-10">
                                  בית הספר יתבקש לקבוע פגישה אחת בין התאריכים {segments.filter(s => s.date_from && s.date_to).map(s => `${formatDateDMY(s.date_from)}-${formatDateDMY(s.date_to)}`).join(" או ")}
                                </div>
                              </div>
                            )}
                            <div className="grid grid-cols-2 gap-3 items-end">
                              <div className="flex flex-col gap-1">
                                <label htmlFor={`mtg-start-${gi}-${ci}-${seg.localId}`} className="text-xs font-medium text-black">מתאריך</label>
                                <DirectStyleDateInput id={`mtg-start-${gi}-${ci}-${seg.localId}`} value={seg.date_from} minDate={dateBounds?.min} maxDate={dateBounds?.max} onChange={v => updateSegment({ date_from: v })} invalid={showValidationErrors && !seg.date_from} />
                              </div>
                              <div className="flex items-end gap-2">
                                <div className="flex flex-col gap-1 flex-1">
                                  <label htmlFor={`mtg-end-${gi}-${ci}-${seg.localId}`} className="text-xs font-medium text-black">עד תאריך</label>
                                  <DirectStyleDateInput id={`mtg-end-${gi}-${ci}-${seg.localId}`} value={seg.date_to} minDate={dateBounds?.min} maxDate={dateBounds?.max} onChange={v => updateSegment({ date_to: v })} invalid={(showValidationErrors && !seg.date_to) || orderInvalid} />
                                </div>
                                {segments.length > 1 && (
                                  <button type="button" onClick={removeSegment} aria-label={`הסרת טווח תאריכים ${segIdx + 1}`}
                                    className="text-slate-400 hover:text-red-500 text-sm h-[30px]">✕</button>
                                )}
                              </div>
                            </div>
                            {orderInvalid && (
                              <p role="alert" className="text-[11px] text-red-600">
                                לא ניתן לבחור בשדה "עד תאריך" מועד המוקדם מהשדה "מתאריך". אנא תקנו את טווח התאריכים.
                              </p>
                            )}
                            {overlappingWith.length > 0 && (
                              <p className="text-[11px] text-amber-600">
                                לתשומת לבכם: קיימת חפיפה עם טווח תאריכים {overlappingWith.join(", ")}.
                              </p>
                            )}
                          </div>
                        );
                      })}
                      {(cond.date_segments || []).length < MAX_MEETING_DATE_SEGMENTS && (
                        <button type="button"
                          onClick={() => updateCondition(gi, ci, { date_segments: [...(cond.date_segments || []), newMeetingDateSegment()] })}
                          className="text-xs text-blue-600 hover:underline self-start">
                          + הוסף טווח תאריכים
                        </button>
                      )}
                    </div>

                    <div className="grid grid-cols-3 gap-3">
                      <div className="flex flex-col gap-1 relative group">
                        <label htmlFor={`mtg-advisor-${gi}-${ci}`} className="text-xs font-medium text-black">יועץ מבצע</label>
                        <select id={`mtg-advisor-${gi}-${ci}`}
                          disabled={cond.meeting_service_type === BY_SERVICE}
                          value={cond.advisor_mode === "manual" ? (cond.advisor_ids?.[0] || "") : "__default__"}
                          onChange={e => {
                            const v = e.target.value;
                            if (v === "__default__") updateCondition(gi, ci, { advisor_mode: "default", advisor_ids: [] });
                            else updateCondition(gi, ci, { advisor_mode: "manual", advisor_ids: [v] });
                          }}
                          className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                          <option value="__default__">
                            {cond.meeting_service_type === BY_SERVICE ? "יועץ מלווה לפי הכרטיס"
                              : cond.meeting_service_type ? `יועץ מלווה [${MEETING_SERVICE_TYPE_LABELS[cond.meeting_service_type]}]` : "יועץ מלווה"}
                          </option>
                          {(orgUsers || []).map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                        </select>
                        <div className="pointer-events-none absolute -top-7 right-0 opacity-0 group-hover:opacity-100 transition-opacity bg-amber-400 text-amber-950 text-[11px] font-medium px-2 py-1 rounded-md shadow-lg whitespace-nowrap z-10">
                          {cond.meeting_service_type === "gefen_current"
                            ? "יועצי הגפן והשוטף מהכרטיס — פגישה אחת עם כולם, במועד שכולם פנויים"
                            : cond.meeting_service_type === BY_SERVICE
                              ? "היועץ המלווה של סוג הפגישה של כל בית ספר, מהכרטיס שלו"
                              : "בהתאם להגדרה בכרטיס בית הספר"}
                        </div>
                      </div>
                      <div className="flex flex-col gap-1 relative group">
                        <label htmlFor={`mtg-duration-${gi}-${ci}`} className="text-xs font-medium text-black">משך הפגישה</label>
                        <select id={`mtg-duration-${gi}-${ci}`}
                          disabled={cond.meeting_service_type === BY_SERVICE}
                          value={cond.duration_mode === "manual" ? String(cond.duration_minutes || 60) : "__default__"}
                          onChange={e => {
                            const v = e.target.value;
                            if (v === "__default__") updateCondition(gi, ci, { duration_mode: "default", duration_minutes: null });
                            else updateCondition(gi, ci, { duration_mode: "manual", duration_minutes: Number(v) });
                          }}
                          className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                          <option value="__default__">
                            {cond.meeting_service_type === BY_SERVICE ? "זמן פגישה לפי הכרטיס"
                              : cond.meeting_service_type === "gefen_current"
                              ? "זמן פגישה [גפן + שוטף]"
                              : cond.meeting_service_type ? `זמן פגישה [${MEETING_SERVICE_TYPE_LABELS[cond.meeting_service_type]}]` : "זמן פגישה"}
                          </option>
                          {DURATION_OPTIONS.map(d => <option key={d} value={d}>{formatDuration(d)}</option>)}
                        </select>
                        <div className="pointer-events-none absolute -top-7 right-0 opacity-0 group-hover:opacity-100 transition-opacity bg-amber-400 text-amber-950 text-[11px] font-medium px-2 py-1 rounded-md shadow-lg whitespace-nowrap z-10">
                          {cond.meeting_service_type === "gefen_current"
                            ? "חיבור זמן הפגישה של גפן ושל שוטף מכרטיס בית הספר (למשל שעה + שעה וחצי = 2:30 שעות)"
                            : cond.meeting_service_type === BY_SERVICE
                              ? "זמן הפגישה של סוג הפגישה של כל בית ספר, מהכרטיס שלו (בפגישת גפן+שוטף — שניהם יחד)"
                              : "בהתאם להקצאה בכרטיס בית הספר"}
                        </div>
                      </div>
                      <div className="flex flex-col gap-1">
                        <label htmlFor={`mtg-location-${gi}-${ci}`} className="text-xs font-medium text-black">מיקום הפגישה</label>
                        <select id={`mtg-location-${gi}-${ci}`} value={cond.meeting_type || "remote"}
                          onChange={e => updateCondition(gi, ci, { meeting_type: e.target.value })}
                          className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                          {MEETING_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                        </select>
                      </div>
                    </div>

                    <MeetingBookingQuestions cond={cond} idPrefix={`mtg-${gi}-${ci}`} showErrors={showValidationErrors}
                      onChange={patch => updateCondition(gi, ci, patch)} />

                    <fieldset className="flex flex-col gap-1.5">
                      <legend className="text-xs font-medium text-black">
                        במידה ולבית הספר כבר קיימת פגישת {cond.meeting_service_type && cond.meeting_service_type !== BY_SERVICE ? MEETING_SERVICE_TYPE_LABELS[cond.meeting_service_type] : "זו"} בטווח התאריכים שהוגדר, האם לבקש לקבוע פגישה נוספת? <span className="text-red-600">(שדה חובה)</span>
                      </legend>
                      <div className={`flex gap-2 ${showValidationErrors && (cond.require_additional_meeting === null || cond.require_additional_meeting === undefined) ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                        {[{ value: true, label: "כן" }, { value: false, label: "לא" }].map(opt => (
                          <button key={String(opt.value)} type="button"
                            aria-pressed={cond.require_additional_meeting === opt.value}
                            onClick={() => updateCondition(gi, ci, { require_additional_meeting: opt.value })}
                            className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                              cond.require_additional_meeting === opt.value
                                ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                : "border-black text-black hover:bg-slate-50"
                            }`}>
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </fieldset>

                    {cond.meeting_service_type && cond.meeting_service_type !== "current" && (
                      <fieldset className="flex flex-col gap-1.5">
                        <legend className="text-xs font-medium text-black">
                          קבצים של אילו שנות לימוד תתבקש המנהלנית להעלות
                          {cond.meeting_service_type === BY_SERVICE && <span className="text-slate-500 font-normal"> (לא חל על פגישות שוטף)</span>}
                        </legend>
                        <div className="flex gap-3">
                          {ACADEMIC_YEARS.map(year => (
                            <label key={year} className="flex items-center gap-1.5 text-sm text-black cursor-pointer">
                              <input
                                type="checkbox"
                                checked={(cond.requested_upload_years || []).includes(year)}
                                onChange={() => {
                                  const cur = new Set(cond.requested_upload_years || []);
                                  if (cur.has(year)) cur.delete(year); else cur.add(year);
                                  const next = Array.from(cur);
                                  updateCondition(gi, ci, { requested_upload_years: next.length ? next : [DEFAULT_ACADEMIC_YEAR] });
                                }}
                                className="w-3.5 h-3.5 rounded accent-blue-600"
                              />
                              {year}
                            </label>
                          ))}
                        </div>
                      </fieldset>
                    )}

                    {needsStageScope(cond) && schoolsIncludeSixYear && (
                      <fieldset className="flex flex-col gap-1.5">
                        <legend className="text-xs font-medium text-black">עבור בתי ספר שש שנתיים בלבד</legend>
                        <p className="text-[11px] text-slate-400">
                          לאילו מהחטיבות תרצו לקבוע פגישה?
                          {cond.meeting_service_type === BY_SERVICE && " (לא חל על פגישות שוטף, שהן לכל בית הספר)"}
                        </p>
                        <div className={`flex flex-wrap gap-2 ${showValidationErrors && !cond.stage_scope ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                          {STAGE_SCOPE_OPTIONS.map(opt => (
                            <button key={opt.value} type="button"
                              aria-pressed={cond.stage_scope === opt.value}
                              onClick={() => updateCondition(gi, ci, { stage_scope: opt.value })}
                              className={`text-[13px] px-2.5 py-1.5 rounded-lg border whitespace-nowrap transition-colors ${
                                cond.stage_scope === opt.value
                                  ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                  : "border-black text-black hover:bg-slate-50"
                              }`}>
                              {opt.label}
                            </button>
                          ))}
                          {onCustomizeStageScope && (() => {
                            const overrideCount = countStageScopeOverrides ? countStageScopeOverrides(cond) : 0;
                            return (
                              <button type="button"
                                onClick={() => onCustomizeStageScope(gi, ci)}
                                className={`text-[13px] px-2.5 py-1.5 rounded-lg border whitespace-nowrap transition-colors ${
                                  overrideCount > 0
                                    ? "border-blue-600 text-blue-700 bg-blue-50 font-semibold"
                                    : "border-black text-black hover:bg-slate-50"
                                }`}>
                                התאמה אישית{overrideCount > 0 ? ` (${overrideCount})` : ""}
                              </button>
                            );
                          })()}
                        </div>
                        {showValidationErrors && !cond.stage_scope && (
                          <p role="alert" className="text-[11px] text-red-600">
                            {onCustomizeStageScope && countStageScopeOverrides?.(cond) > 0
                              ? "יש לבחור אפשרות שתחול על בתי הספר השש-שנתיים שלא נבחרו בהתאמה האישית"
                              : "יש לבחור לאילו חטיבות מיועדת הפגישה (רלוונטי לבתי ספר שש-שנתיים)"}
                          </p>
                        )}
                      </fieldset>
                    )}
                  </div>
                ) : cond.type === "meeting" ? (
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-xs text-black col-span-2">
                      שדה
                      <div className="mt-0.5">
                        <FieldPickerButton
                          value="meeting:has"
                          fieldOptions={fieldOptions}
                          goalOptions={goalOptions}
                          controlLetterFields={controlLetterFields}
                          allowMeeting
                          onConfirm={keys => handleFieldPick(gi, ci, keys)}
                        />
                      </div>
                    </label>
                    <label className="text-xs text-black">
                      קיימת/אין
                      <select value={cond.negate ? "no" : "yes"} onChange={e => updateCondition(gi, ci, { negate: e.target.value === "no" })}
                        className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                        <option value="yes">יש פגישה</option>
                        <option value="no">אין פגישה</option>
                      </select>
                    </label>
                    <label className="text-xs text-black">
                      סוג פגישה
                      <select value={cond.meeting_service_type} onChange={e => updateCondition(gi, ci, { meeting_service_type: e.target.value })}
                        className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                        <option value="">כל סוג</option>
                        {(meetingTypes || []).map(mt => <option key={mt} value={mt}>{MEETING_SERVICE_TYPE_LABELS[mt] || mt}</option>)}
                      </select>
                    </label>
                    <label className="text-xs text-black">
                      סטטוס פגישה
                      <select value={cond.status || ""} onChange={e => updateCondition(gi, ci, { status: e.target.value })}
                        className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                        <option value="">כל סטטוס</option>
                        {MEETING_CONDITION_STATUS_OPTIONS.map(s => <option key={s.value} value={s.value}>{s.label}</option>)}
                      </select>
                    </label>
                    <label className="text-xs text-black">
                      מיקום פגישה
                      <select value={cond.meeting_type || ""} onChange={e => updateCondition(gi, ci, { meeting_type: e.target.value })}
                        className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                        <option value="">כל מיקום</option>
                        {MEETING_TYPE_OPTIONS.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
                      </select>
                    </label>
                    <label className="text-xs text-black">
                      מתאריך
                      <div className="mt-0.5">
                        <TaskDateTimeInput
                          dateOnly
                          value={cond.date_from}
                          onChange={v => updateCondition(gi, ci, { date_from: v })}
                        />
                      </div>
                    </label>
                    <label className="text-xs text-black">
                      עד תאריך
                      <div className="mt-0.5">
                        <TaskDateTimeInput
                          dateOnly
                          value={cond.date_to}
                          onChange={v => updateCondition(gi, ci, { date_to: v })}
                        />
                      </div>
                    </label>
                  </div>
                ) : cond.type === "goal" ? (
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-xs text-black col-span-2">
                      יעד
                      <div className="mt-0.5">
                        <FieldPickerButton
                          value={`goal:${cond.goal_key}`}
                          fieldOptions={fieldOptions}
                          goalOptions={goalOptions}
                          controlLetterFields={controlLetterFields}
                          allowMeeting={allowedTypes.includes("meeting")}
                          onConfirm={keys => handleFieldPick(gi, ci, keys)}
                        />
                      </div>
                    </label>
                    <label className="text-xs text-black">
                      סוג תקציב
                      <select value={(cond.budget_names || [])[0] || ""}
                        onChange={e => updateCondition(gi, ci, { budget_names: e.target.value ? [e.target.value] : [] })}
                        className="w-full mt-0.5 h-[30px] text-xs border border-black rounded-lg px-2 bg-white">
                        <option value="">בחר</option>
                        {/* "גפן" listed first — the overwhelmingly common case (see
                        EMPTY_GOAL_CONDITION's own default) — ahead of backend's
                        BUDGET_NAME_OPTIONS order, which happens to list "גפן חירום" first. */}
                        {[...(budgetNameOptions || [])].sort((a, b) => (a.value === "גפן" ? -1 : b.value === "גפן" ? 1 : 0))
                          .map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                    </label>
                    <div className="text-xs text-black">
                      {goalValueContext === "audience" ? "מצב נוכחי" : "ערך מדד הצלחה"}
                      <MultiSelectChips
                        options={(goalValueOptions || []).map(v => ({
                          value: v.value,
                          label: goalValueContext === "audience" ? (GOAL_STATUS_LABELS[v.value] || v.label) : v.label,
                        }))}
                        selected={toValueArray(cond.value)}
                        onChange={v => updateCondition(gi, ci, { value: v })}
                        heightClassName="h-[30px]"
                      />
                    </div>
                  </div>
                ) : cond.type === "control_letter" ? (() => {
                  const clOpt = (controlLetterFields || []).find(f => f.field === cond.field);
                  const ops = OPS_BY_TYPE[clOpt?.type] || OPS_BY_TYPE.text;
                  return (
                    <div className="grid grid-cols-2 gap-2">
                      <label className="text-xs text-black col-span-2">
                        שדה
                        <div className="mt-0.5">
                          <FieldPickerButton
                            value={`control_letter:${cond.field}`}
                            fieldOptions={fieldOptions}
                            goalOptions={goalOptions}
                            controlLetterFields={controlLetterFields}
                            allowMeeting={allowedTypes.includes("meeting")}
                            onConfirm={keys => handleFieldPick(gi, ci, keys)}
                          />
                        </div>
                      </label>
                      {clOpt?.type !== "select" && ops.length > 1 && (
                        <label className="text-xs text-black">
                          יחס
                          <select value={cond.op} onChange={e => updateCondition(gi, ci, { op: e.target.value })}
                            className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                            {ops.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          </select>
                        </label>
                      )}
                      <label className="text-xs text-black col-span-2">
                        ערך
                        {(() => {
                          if (clOpt?.options) {
                            return (
                              <MultiSelectChips
                                options={clOpt.options}
                                selected={toValueArray(cond.value)}
                                onChange={v => updateCondition(gi, ci, { value: v })}
                              />
                            );
                          }
                          if (clOpt?.type === "number") {
                            return (
                              <input type="number" value={cond.value} onChange={e => updateCondition(gi, ci, { value: e.target.value })}
                                className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white" />
                            );
                          }
                          return (
                            <input value={cond.value} onChange={e => updateCondition(gi, ci, { value: e.target.value })}
                              className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white" />
                          );
                        })()}
                      </label>
                    </div>
                  );
                })() : (() => {
                  const opt = (fieldOptions || []).find(f => f.field === cond.field);
                  const ops = OPS_BY_TYPE[opt?.type] || OPS_BY_TYPE.text;
                  const isBool = opt?.type === "bool";
                  const isSelect = opt?.type === "select";
                  return (
                    <div className={`grid gap-2 ${isBool || isSelect ? "grid-cols-2" : "grid-cols-3"}`}>
                      <label className="text-xs text-black col-span-1">
                        שדה
                        <div className="mt-0.5">
                          <FieldPickerButton
                            value={cond.field}
                            fieldOptions={fieldOptions}
                            goalOptions={goalOptions}
                            controlLetterFields={controlLetterFields}
                            allowMeeting={allowedTypes.includes("meeting")}
                            onConfirm={keys => handleFieldPick(gi, ci, keys)}
                          />
                        </div>
                      </label>
                      {!isBool && !isSelect && ops.length > 1 && (
                        <label className="text-xs text-black col-span-1">
                          יחס
                          <select value={cond.op} onChange={e => updateCondition(gi, ci, { op: e.target.value })}
                            className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white">
                            {ops.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          </select>
                        </label>
                      )}
                      <label className="text-xs text-black col-span-1">
                        {valueFieldLabel}
                        {(() => {
                          if (opt?.options && SEARCHABLE_SELECT_FIELDS.has(cond.field)) {
                            return (
                              <SearchableMultiSelect
                                options={opt.options}
                                selected={toValueArray(cond.value)}
                                onChange={v => updateCondition(gi, ci, { value: v })}
                              />
                            );
                          }
                          if (opt?.options) {
                            return (
                              <MultiSelectChips
                                options={opt.options}
                                selected={toValueArray(cond.value)}
                                onChange={v => updateCondition(gi, ci, { value: v })}
                              />
                            );
                          }
                          if (opt?.type === "number") {
                            return (
                              <input type="number" value={cond.value} onChange={e => updateCondition(gi, ci, { value: e.target.value })}
                                className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white" />
                            );
                          }
                          if (opt?.type === "text" && opt?.table === "schools" && allSchools) {
                            return (
                              <TypeaheadValueInput
                                value={cond.value}
                                options={uniq(allSchools.map(s => s[cond.field]))}
                                onChange={v => updateCondition(gi, ci, { value: v })}
                              />
                            );
                          }
                          return (
                            <input value={cond.value} onChange={e => updateCondition(gi, ci, { value: e.target.value })}
                              className="w-full mt-0.5 text-xs border border-black rounded-lg px-2 py-1.5 bg-white" />
                          );
                        })()}
                      </label>
                    </div>
                  );
                })()}
              </div>
              </div>
              );
            })}
            <div className="flex items-center gap-2">
              <button onClick={() => addCondition(gi)} className="text-xs px-3 py-1.5 rounded-full font-medium bg-slate-100 text-black hover:bg-slate-200 whitespace-nowrap">
                {addConditionLabel}
              </button>
              {!hideGroupChrome && gi === groups.length - 1 && (
                <button onClick={addGroup} className="text-xs px-3 py-1.5 rounded-full font-medium bg-slate-100 text-black hover:bg-slate-200 whitespace-nowrap">
                  + הוסף קבוצת "או"
                </button>
              )}
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
