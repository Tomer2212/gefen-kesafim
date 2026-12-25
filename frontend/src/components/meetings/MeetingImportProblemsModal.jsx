import { useState } from "react";
import axios from "axios";
import * as XLSX from "xlsx";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { useCalendarSync } from "../../context/CalendarSyncContext";
import { ACADEMIC_YEARS } from "../../constants/academicYears";
import {
  MEETING_IMPORT_CHUNK_SIZE,
  normalizeImportStatus,
  normalizeImportMeetingType,
  normalizeImportServiceType,
} from "../../constants/meetingImportFieldConfig";
import {
  MEETING_STATUS_OPTIONS,
  MEETING_TYPE_OPTIONS,
  MEETING_SERVICE_TYPE_OPTIONS,
} from "./constants";
import { DISTRICT_OPTIONS } from "../../constants/clientEntities";
import DateField from "../DateField";

// Tags school-data writes for the school card's "תיעוד פעולות" log (backend school_activity.py).
const SURFACE_HEADERS = { headers: { "X-Client-Surface": "import" } };

// The three free-text label fields a past-mode import may carry values for that don't match
// the app's closed option lists — mapped once (per distinct value) in the section below.
const UNRECOGNIZED_FIELD_CONFIG = {
  unrecognized_status:       { overrideKey: "status_override",               rawKey: "status",               label: "סטטוס", options: MEETING_STATUS_OPTIONS,       normalize: normalizeImportStatus },
  unrecognized_meeting_type: { overrideKey: "meeting_type_override",         rawKey: "meeting_type",         label: "מיקום", options: MEETING_TYPE_OPTIONS,         normalize: normalizeImportMeetingType },
  unrecognized_service_type: { overrideKey: "meeting_service_type_override", rawKey: "meeting_service_type", label: "סוג",   options: MEETING_SERVICE_TYPE_OPTIONS, normalize: normalizeImportServiceType },
};
const KEEP_RAW = "__keep__";

// schools.stage, shown as "חשבונות במערכת גפן" — see SchoolPage.jsx's SCHOOL_STAGE_OPTIONS.
const STAGE_OPTIONS = [
  { value: "", label: "בחר חשבונות במערכת גפן" },
  { value: "yesodi", label: "חשבון אחד – יסודי" },
  { value: "beinayim", label: 'חשבון אחד – חט"ב' },
  { value: "tikkon", label: "חשבון אחד – עליונה" },
  { value: "sheshshnati", label: 'שני חשבונות – חט"ב + עליונה' },
  { value: "other", label: "אחר" },
];
const STAGE_SCOPE_OPTIONS = [
  { value: "tichon", label: "תיכון" },
  { value: "chativa", label: 'חט"ב' },
  { value: "both", label: "שתיהן" },
];
const CONTACT_ROLES = [
  { key: "principal", label: "מנהל/ת" },
  { key: "secretary", label: "מנהלנ/ית" },
  { key: "finance_contact", label: "אחראי/ת כספים" },
];
const PROBLEM_TITLES = {
  school_not_found: "בית ספר לא נמצא",
  invalid_date: "לא ניתן לפענח את התאריך",
  invalid_time_start: "לא ניתן לפענח את שעת ההתחלה",
  invalid_time_end: "לא ניתן לפענח את שעת הסיום",
  academic_year_out_of_range: "תאריך מחוץ לשנות הלימודים המוכרות",
  mode_date_mismatch: "אי-התאמה בין מצב הייבוא לתאריך השורה",
  advisor_unresolved: "לא נמצא יועץ תואם",
  advisor_unmatched_past: "יועץ מבצע לא זוהה",
  stage_scope_ambiguous: "היקף פגישה לא ברור (בית ספר שש-שנתי)",
  calendar_conflict: "התנגשות ביומן Outlook",
  possible_duplicate: "ייתכן שזו כפילות של פגישה קיימת",
  unrecognized_status: "ערך סטטוס לא מזוהה",
  unrecognized_meeting_type: "ערך מיקום לא מזוהה",
  unrecognized_service_type: "ערך סוג לא מזוהה",
  unrecognized_participant_role: "תפקיד משתתף לא מזוהה",
};

function normStr(s) { return (s || "").trim().toLowerCase(); }

function InvalidDateFix({ rowIndex, onConfirm }) {
  const [value, setValue] = useState("");
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={`fix-date-${rowIndex}`} className="sr-only">תאריך מתוקן</label>
      <DateField id={`fix-date-${rowIndex}`} value={value} onChange={setValue}
        className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white" />
      <button type="button" disabled={!value} onClick={() => onConfirm(value)}
        className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
        אישור תאריך
      </button>
    </div>
  );
}

function InvalidTimeFix({ rowIndex, fieldKey, onConfirm }) {
  const [value, setValue] = useState("");
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={`fix-time-${fieldKey}-${rowIndex}`} className="sr-only">שעה מתוקנת</label>
      <input id={`fix-time-${fieldKey}-${rowIndex}`} type="time" value={value} onChange={e => setValue(e.target.value)}
        className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white" />
      <button type="button" disabled={!value} onClick={() => onConfirm(value)}
        className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
        אישור שעה
      </button>
    </div>
  );
}

function QuickAddSchoolForm({ row, orgUsers, academicYear, onCreated, onCancel }) {
  const [draft, setDraft] = useState({
    name: row.data.school_name || "", symbol: row.data.school_symbol || "", stage: "", city: "", authority: "", district: "",
    service_type: "",
    advisor_gefen: "", advisor_current: "", advisor_district: "",
    principal_name: "", principal_phone: "", principal_email: "",
    secretary_name: "", secretary_phone: "", secretary_email: "",
    finance_contact_name: "", finance_contact_phone: "", finance_contact_email: "",
    coordinator_email: "", coordinator_phone: "",
  });
  const [needsCoordinatorPick, setNeedsCoordinatorPick] = useState(false);
  const [pickedRole, setPickedRole] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState(null);
  const [conflict, setConflict] = useState(null); // {existing_school_id, existing_school_name, existing_school_status}

  function set(patch) { setDraft(p => ({ ...p, ...patch })); }

  const contactsEntered = CONTACT_ROLES.filter(r => draft[`${r.key}_name`]?.trim())
    .map(r => ({ role: r.key, label: r.label, name: draft[`${r.key}_name`], phone: draft[`${r.key}_phone`], email: draft[`${r.key}_email`] }));

  const requiredOk = draft.name.trim() && draft.symbol.trim() && draft.stage && draft.city.trim() && draft.authority.trim() && draft.district
    && (draft.coordinator_email.trim() || draft.coordinator_phone.trim());

  async function handleSubmit() {
    if (!requiredOk) { setError("יש למלא את כל שדות החובה, כולל לפחות פרט זיהוי אחד של מתאם הפגישות"); return; }
    setError(null);
    setConflict(null);

    let coordinatorRole = null;
    let autoSecretary = null;
    if (contactsEntered.length === 0) {
      coordinatorRole = "secretary";
      autoSecretary = {
        secretary_name: "מתאם פגישות",
        secretary_phone: draft.coordinator_phone.trim() || null,
        secretary_email: draft.coordinator_email.trim() || null,
      };
    } else {
      const emailMatches = contactsEntered.filter(c => draft.coordinator_email.trim() && normStr(c.email) === normStr(draft.coordinator_email));
      const phoneMatches = contactsEntered.filter(c => draft.coordinator_phone.trim() && normStr(c.phone) === normStr(draft.coordinator_phone));
      const matchedRoles = new Set([...emailMatches, ...phoneMatches].map(c => c.role));
      if (matchedRoles.size === 1) {
        coordinatorRole = [...matchedRoles][0];
      } else if (pickedRole) {
        coordinatorRole = pickedRole;
      } else {
        setNeedsCoordinatorPick(true);
        return;
      }
    }

    setCreating(true);
    try {
      const payload = {
        name: draft.name.trim(), symbol: draft.symbol.trim(), stage: draft.stage,
        city: draft.city.trim(), authority: draft.authority.trim(), district: draft.district,
        meeting_coordinator: coordinatorRole,
      };
      for (const c of contactsEntered) {
        payload[`${c.role}_name`] = c.name.trim();
        if (c.phone?.trim()) payload[`${c.role}_phone`] = c.phone.trim();
        if (c.email?.trim()) payload[`${c.role}_email`] = c.email.trim();
      }
      if (autoSecretary) Object.assign(payload, autoSecretary);

      const res = await axios.post("/schools/", payload, SURFACE_HEADERS);
      const newSchoolId = res.data.id;

      if (draft.service_type) {
        try {
          await axios.put(`/schools/${newSchoolId}/year-admin-data`, { service_type: draft.service_type }, { params: { academic_year: academicYear }, ...SURFACE_HEADERS });
        } catch (e) { /* non-fatal, matches CLAUDE.md enrichment rule */ }
      }
      for (const div of ["gefen", "current", "district"]) {
        const advisorId = draft[`advisor_${div}`];
        if (advisorId) {
          try { await axios.post(`/schools/${newSchoolId}/advisors/${div}`, { advisor_id: advisorId }, SURFACE_HEADERS); } catch (e) { /* non-fatal */ }
        }
      }
      onCreated(newSchoolId, draft.name.trim());
    } catch (e) {
      const detail = e?.response?.data?.detail;
      if (e?.response?.status === 409 && detail?.code === "duplicate_symbol") {
        setConflict(detail);
      } else {
        setError(typeof detail === "string" ? detail : "יצירת בית הספר נכשלה — נסה שוב");
      }
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="bg-white rounded-lg border border-amber-200 p-3 space-y-3 mt-2">
      <p className="text-xs font-semibold text-slate-700">הוספת בית ספר חדש (טופס מקוצר)</p>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label htmlFor={`qa-name-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">שם מוסד *</label>
          <input id={`qa-name-${row.row_index}`} value={draft.name} onChange={e => set({ name: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
        <div>
          <label htmlFor={`qa-symbol-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">סמל מוסד *</label>
          <input id={`qa-symbol-${row.row_index}`} value={draft.symbol} onChange={e => set({ symbol: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
        <div>
          <label htmlFor={`qa-stage-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">חשבונות במערכת גפן *</label>
          <select id={`qa-stage-${row.row_index}`} value={draft.stage} onChange={e => set({ stage: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full bg-white">
            {STAGE_OPTIONS.map(s => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </div>
        <div>
          <label htmlFor={`qa-city-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">עיר *</label>
          <input id={`qa-city-${row.row_index}`} value={draft.city} onChange={e => set({ city: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
        <div>
          <label htmlFor={`qa-authority-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">בעלות *</label>
          <input id={`qa-authority-${row.row_index}`} value={draft.authority} onChange={e => set({ authority: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
        <div>
          <label htmlFor={`qa-district-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">מחוז *</label>
          <select id={`qa-district-${row.row_index}`} value={draft.district} onChange={e => set({ district: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full bg-white">
            <option value="">בחר מחוז</option>
            {DISTRICT_OPTIONS.map(d => <option key={d} value={d}>{d}</option>)}
          </select>
        </div>
      </div>

      <div className="h-px bg-slate-100" />
      <p className="text-[11px] text-slate-500">אנשי קשר (אופציונלי)</p>
      {CONTACT_ROLES.map(r => (
        <div key={r.key} className="grid grid-cols-3 gap-2">
          <input aria-label={`שם ${r.label}`} placeholder={`שם ${r.label}`} value={draft[`${r.key}_name`]}
            onChange={e => set({ [`${r.key}_name`]: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
          <input aria-label={`טלפון ${r.label}`} placeholder={`טלפון ${r.label}`} value={draft[`${r.key}_phone`]}
            onChange={e => set({ [`${r.key}_phone`]: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
          <input aria-label={`מייל ${r.label}`} placeholder={`מייל ${r.label}`} value={draft[`${r.key}_email`]}
            onChange={e => set({ [`${r.key}_email`]: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
        </div>
      ))}

      <div className="h-px bg-slate-100" />
      <p className="text-[11px] text-slate-500">זיהוי מתאם/ת פגישות — נדרש לפחות אחד (לצורך שיוך, לא נשמר כשדה)</p>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label htmlFor={`qa-coord-email-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">מייל מתאם/ת פגישות</label>
          <input id={`qa-coord-email-${row.row_index}`} value={draft.coordinator_email} onChange={e => set({ coordinator_email: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
        <div>
          <label htmlFor={`qa-coord-phone-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">טלפון מתאם/ת פגישות</label>
          <input id={`qa-coord-phone-${row.row_index}`} value={draft.coordinator_phone} onChange={e => set({ coordinator_phone: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
        </div>
      </div>

      <div className="h-px bg-slate-100" />
      <p className="text-[11px] text-slate-500">אופציונלי: סוג שירות ויועץ מלווה לפי חלוקה</p>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label htmlFor={`qa-service-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">סוג שירות</label>
          <select id={`qa-service-${row.row_index}`} value={draft.service_type} onChange={e => set({ service_type: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full bg-white">
            <option value="">— לא נבחר —</option>
            <option value="gefen">גפן</option>
            <option value="current">שוטף</option>
            <option value="gefen_current">גפן+שוטף</option>
            <option value="district">מחוז</option>
            <option value="takuma">תקומה</option>
          </select>
        </div>
        {["gefen", "current", "district"].map(div => (
          <div key={div}>
            <label htmlFor={`qa-advisor-${div}-${row.row_index}`} className="text-[11px] text-slate-500 block mb-0.5">
              יועץ מלווה — {div === "gefen" ? "גפן" : div === "current" ? "שוטף" : "מחוז"}
            </label>
            <select id={`qa-advisor-${div}-${row.row_index}`} value={draft[`advisor_${div}`]} onChange={e => set({ [`advisor_${div}`]: e.target.value })} className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full bg-white">
              <option value="">— לא נבחר —</option>
              {orgUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
            </select>
          </div>
        ))}
      </div>

      {needsCoordinatorPick && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-2.5 space-y-1.5">
          <p className="text-xs text-amber-800">לא ניתן היה לזהות אוטומטית את מתאם/ת הפגישות — יש לבחור מבין אנשי הקשר שהוזנו:</p>
          <select aria-label="בחר מתאם/ת פגישות" value={pickedRole} onChange={e => setPickedRole(e.target.value)} className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
            <option value="">בחר...</option>
            {contactsEntered.map(c => <option key={c.role} value={c.role}>{c.label} ({c.name})</option>)}
          </select>
        </div>
      )}

      {error && <p role="alert" className="text-xs text-red-600">{error}</p>}

      {conflict && !conflict.existing_school_id && (
        <p role="alert" className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg p-2.5">
          בית ספר עם סמל מוסד זה כבר קיים במערכת, ואין לך גישה אליו — פנו למנהל.
        </p>
      )}
      {conflict?.existing_school_id && (
        <div role="alert" className="bg-amber-50 border border-amber-200 rounded-lg p-2.5 space-y-1.5">
          <p className="text-xs text-amber-800">
            בית ספר עם סמל מוסד זה כבר קיים במערכת — <b>{conflict.existing_school_name}</b>
            {conflict.existing_school_status === "pending_deletion" ? " (בסל מחזור)" : conflict.existing_school_status === "directory" ? " (פתחו אותו בעבר ממאגר בתי הספר — בכרטיס שלו אפשר להוסיף אותו לרשימת הלקוחות)" : ""}.
          </p>
          <button type="button" onClick={() => onCreated(conflict.existing_school_id, conflict.existing_school_name)}
            className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
            קשר את הפגישה לבית ספר זה
          </button>
        </div>
      )}

      <div className="flex items-center gap-2">
        <button type="button" onClick={handleSubmit} disabled={creating || !requiredOk || (needsCoordinatorPick && !pickedRole)}
          className="text-xs px-3 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
          {creating ? "יוצר..." : "צור בית ספר ושייך לשורה"}
        </button>
        <button type="button" onClick={onCancel} className="text-xs px-3 py-1.5 rounded-lg font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
      </div>
    </div>
  );
}

const IGNORE_PARTICIPANT_ROLE = "__ignore__";

// "יועץ מבצע" values that matched no user — mapped once per distinct value (all its rows).
// Only a past row (advisor_unmatched_past) may be kept as free text; a future meeting needs a user.
const ADVISOR_PROBLEM_TYPES = new Set(["advisor_unresolved", "advisor_unmatched_past"]);
const FREE_TEXT_REASON_LABELS = {
  keep_text: "נבחר לשמור כטקסט חופשי (לא נמצא משתמש תואם)",
  no_match: "לא נמצא משתמש תואם — נשמר כטקסט חופשי",
  text_mode: "נבחר בתחילת הייבוא: שמירה כטקסט חופשי בלבד",
};

export default function MeetingImportProblemsModal({ mode, durationPriority, advisorLinkMode = null, rows, schoolsContacts = {}, orgUsers, academicYear, onSubmit, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const { openCalendarSync } = useCalendarSync();
  const [resolvedKeys, setResolvedKeys] = useState(new Set());
  const [excludedRows, setExcludedRows] = useState(new Set());
  const [rowResolutions, setRowResolutions] = useState({}); // row_index -> partial resolution fields
  const [quickAddOpenFor, setQuickAddOpenFor] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const [submitProgress, setSubmitProgress] = useState(null); // { done, total } while chunking /commit
  const [submitResult, setSubmitResult] = useState(null);
  const [bulkHistoricalBusy, setBulkHistoricalBusy] = useState(false);
  const [bulkHistoricalError, setBulkHistoricalError] = useState(null);

  // rawValue is only passed for problem types that can occur more than once per row with
  // different raw text (currently just unrecognized_participant_role — a cell like "מנהל,
  // רכז לא קיים" can carry two distinct unmatched tokens on the SAME row, unlike
  // status/meeting_type/meeting_service_type which are each a single column, so at most one
  // problem of that type per row). Omitting it keeps the original per-(type,row) key.
  function key(type, rowIndex, rawValue) { return rawValue === undefined ? `${type}:${rowIndex}` : `${type}:${rowIndex}:${rawValue}`; }
  function isResolved(type, rowIndex, rawValue) { return resolvedKeys.has(key(type, rowIndex, rawValue)); }
  function markResolved(type, rowIndex, rawValue) { setResolvedKeys(prev => new Set(prev).add(key(type, rowIndex, rawValue))); }
  function setRowField(rowIndex, patch) {
    setRowResolutions(prev => ({ ...prev, [rowIndex]: { ...prev[rowIndex], ...patch } }));
  }
  function toggleExcluded(rowIndex) {
    setExcludedRows(prev => {
      const next = new Set(prev);
      next.has(rowIndex) ? next.delete(rowIndex) : next.add(rowIndex);
      return next;
    });
  }

  const problemRows = rows.filter(r => r.problems.length > 0);
  const okCount = rows.length - problemRows.length;

  function rowUnresolvedCount(r) {
    if (excludedRows.has(r.row_index)) return 0;
    return r.problems.filter(p => !isResolved(p.type, r.row_index, p.type === "unrecognized_participant_role" ? p.raw_value : undefined)).length;
  }
  const remainingRows = problemRows.filter(r => rowUnresolvedCount(r) > 0);
  const allClear = remainingRows.length === 0;

  const unresolvedSchoolNotFoundRows = problemRows.filter(r =>
    !excludedRows.has(r.row_index) && r.problems.some(p => p.type === "school_not_found") && !isResolved("school_not_found", r.row_index)
  );

  // "קח את בתי הספר מהמאגר" — every unresolved school_not_found row is matched by its symbol to
  // the national school directory (the org's directory copy: off the client list, its meetings on
  // its own card, open to everyone). A symbol the directory doesn't know stays a problem — pick a
  // school for that row or skip it. Nothing "historical" is created.
  async function handleBulkCreateHistorical() {
    if (!unresolvedSchoolNotFoundRows.length) return;
    const bySymbol = new Map();
    for (const r of unresolvedSchoolNotFoundRows) {
      const symbol = (r.data.school_symbol || "").trim();
      if (symbol && !bySymbol.has(symbol)) bySymbol.set(symbol, r.data.school_name || "");
    }
    setBulkHistoricalBusy(true);
    setBulkHistoricalError(null);
    try {
      const payload = { schools: [...bySymbol.entries()].map(([symbol, name]) => ({ symbol, name })) };
      // One directory adopt per new school — a long list takes longer than the default timeout.
      const res = await axios.post("/schools/meetings/import/historical-schools", payload, { timeout: 180000 });
      const created = res.data.created || {};
      const missing = res.data.not_in_directory || [];
      for (const r of unresolvedSchoolNotFoundRows) {
        const symbol = (r.data.school_symbol || "").trim();
        const schoolId = created[symbol];
        if (schoolId) {
          setRowField(r.row_index, { school_id: schoolId });
          markResolved("school_not_found", r.row_index);
        }
      }
      const notes = [];
      if (missing.length) notes.push(`${missing.length === 1 ? "הסמל" : "הסמלים"} ${missing.join(", ")} לא ${missing.length === 1 ? "נמצא" : "נמצאו"} במאגר בתי הספר — יש לבחור את בית הספר הנכון בשורה או לדלג עליה.`);
      if (res.data.errors?.length) notes.push(`חלק מהפעולה נכשל: ${res.data.errors.join(", ")}`);
      if (notes.length) setBulkHistoricalError(notes.join(" "));
    } catch (e) {
      setBulkHistoricalError(e?.response?.data?.detail ? String(e.response.data.detail) : "הפעולה נכשלה — נסה שוב");
    } finally {
      setBulkHistoricalBusy(false);
    }
  }

  function handleBulkSkipSchoolNotFound() {
    setExcludedRows(prev => {
      const next = new Set(prev);
      unresolvedSchoolNotFoundRows.forEach(r => next.add(r.row_index));
      return next;
    });
  }

  const unresolvedConflictRows = problemRows.filter(r =>
    !excludedRows.has(r.row_index) && r.problems.some(p => p.type === "calendar_conflict") && !isResolved("calendar_conflict", r.row_index)
  );

  // "כלול את כל הפגישות המתנגשות" — same "resolve many rows at once" idea as the
  // school_not_found banner above, requested specifically so an org that already knows it
  // wants every conflicting row included anyway doesn't have to click "לכלול למרות ההתנגשות"
  // on each one separately. Purely local state (accept_conflict is a client-side resolution
  // flag re-sent on /commit, same as the per-row button) — no server round trip needed.
  function handleBulkAcceptConflicts() {
    for (const r of unresolvedConflictRows) {
      setRowField(r.row_index, { accept_conflict: true });
      markResolved("calendar_conflict", r.row_index);
    }
  }

  // Distinct unrecognized status/מיקום/סוג values across the batch, one mapping control each
  // (not one per row). Same "resolve many rows at once" idea as the school_not_found banner.
  const unrecognizedGroups = (() => {
    const groups = new Map(); // `${type}|${rawValue}` -> { type, rawValue, cfg, rowIndexes, unresolvedCount }
    for (const r of problemRows) {
      if (excludedRows.has(r.row_index)) continue;
      for (const p of r.problems) {
        const cfg = UNRECOGNIZED_FIELD_CONFIG[p.type];
        if (!cfg) continue;
        const raw = p.raw_value ?? "";
        const k = `${p.type}|${raw}`;
        if (!groups.has(k)) groups.set(k, { type: p.type, rawValue: raw, cfg, rowIndexes: [], unresolvedCount: 0 });
        const g = groups.get(k);
        g.rowIndexes.push(r.row_index);
        if (!isResolved(p.type, r.row_index)) g.unresolvedCount += 1;
      }
    }
    return [...groups.values()].filter(g => g.unresolvedCount > 0);
  })();

  function mapUnrecognizedValue(group, choice) {
    if (!choice) return;
    setRowResolutions(prev => {
      const next = { ...prev };
      for (const idx of group.rowIndexes) {
        next[idx] = { ...next[idx], [group.cfg.overrideKey]: choice };
      }
      return next;
    });
    setResolvedKeys(prev => {
      const next = new Set(prev);
      for (const idx of group.rowIndexes) next.add(key(group.type, idx));
      return next;
    });
  }

  // Distinct unrecognized participant-role tokens, grouped by (school_id, rawValue) rather
  // than rawValue alone — unlike status/מיקום/סוג, the same raw text (e.g. "רכז") can mean a
  // different extra_contacts role (or nothing) at a different school, so the set of resolution
  // options is school-specific (schoolsContacts[schoolId].options, from the validate response),
  // not a fixed global list like UNRECOGNIZED_FIELD_CONFIG's other three types.
  const participantRoleGroups = (() => {
    const groups = new Map(); // `${schoolId}|${rawValue}` -> { schoolId, rawValue, options, schoolName, rowIndexes, unresolvedCount }
    for (const r of problemRows) {
      if (excludedRows.has(r.row_index)) continue;
      for (const p of r.problems) {
        if (p.type !== "unrecognized_participant_role") continue;
        const schoolId = p.school_id;
        const raw = p.raw_value ?? "";
        const k = `${schoolId}|${raw}`;
        if (!groups.has(k)) {
          const schoolInfo = schoolsContacts[schoolId];
          groups.set(k, {
            schoolId, rawValue: raw,
            schoolName: schoolInfo?.name || "",
            options: schoolInfo?.options || [],
            rowIndexes: [], unresolvedCount: 0,
          });
        }
        const g = groups.get(k);
        g.rowIndexes.push(r.row_index);
        if (!isResolved(p.type, r.row_index, raw)) g.unresolvedCount += 1;
      }
    }
    return [...groups.values()].filter(g => g.unresolvedCount > 0);
  })();

  function mapParticipantRoleValue(group, choice) {
    if (!choice) return;
    setRowResolutions(prev => {
      const next = { ...prev };
      for (const idx of group.rowIndexes) {
        const existing = next[idx]?.participant_role_overrides || {};
        next[idx] = { ...next[idx], participant_role_overrides: { ...existing, [group.rawValue]: choice } };
      }
      return next;
    });
    setResolvedKeys(prev => {
      const next = new Set(prev);
      for (const idx of group.rowIndexes) next.add(key("unrecognized_participant_role", idx, group.rawValue));
      return next;
    });
  }

  const advisorGroups = (() => {
    const groups = new Map(); // `${type}|${rawValue}` -> { type, rawValue, suggestedId, rowIndexes, unresolvedCount }
    for (const r of problemRows) {
      if (excludedRows.has(r.row_index)) continue;
      for (const p of r.problems) {
        if (!ADVISOR_PROBLEM_TYPES.has(p.type)) continue;
        const raw = p.raw_value ?? "";
        const k = `${p.type}|${raw}`;
        if (!groups.has(k)) groups.set(k, { type: p.type, rawValue: raw, suggestedId: p.suggested_advisor_id || null, rowIndexes: [], unresolvedCount: 0 });
        const g = groups.get(k);
        g.rowIndexes.push(r.row_index);
        if (!isResolved(p.type, r.row_index)) g.unresolvedCount += 1;
      }
    }
    return [...groups.values()].filter(g => g.unresolvedCount > 0);
  })();
  const keepTextAdvisorGroups = advisorGroups.filter(g => g.type === "advisor_unmatched_past");

  // choice = a user id, or KEEP_RAW (past rows only) = save the file's text without a user.
  function mapAdvisorGroups(groupsToMap, choice) {
    if (!choice) return;
    const patch = choice === KEEP_RAW
      ? { resolved_advisor_id: null, advisor_keep_text: true }
      : { resolved_advisor_id: choice, advisor_keep_text: false };
    setRowResolutions(prev => {
      const next = { ...prev };
      for (const g of groupsToMap) for (const idx of g.rowIndexes) next[idx] = { ...next[idx], ...patch };
      return next;
    });
    setResolvedKeys(prev => {
      const next = new Set(prev);
      for (const g of groupsToMap) for (const idx of g.rowIndexes) next.add(key(g.type, idx));
      return next;
    });
  }

  // Advisors the server matched by itself (exact email / unique full name), one entry per file
  // value + user — shown for transparency, and each can still be changed for all its rows.
  const autoLinkedGroups = (() => {
    const groups = new Map(); // `${rawValue}|${autoId}` -> { rawValue, autoId, rowIndexes }
    for (const r of rows) {
      if (excludedRows.has(r.row_index)) continue;
      const autoId = r.data.resolved_advisor_id;
      if (!autoId || r.problems.some(p => ADVISOR_PROBLEM_TYPES.has(p.type))) continue;
      const raw = ((mode === "past" ? r.data.advisor_name_text : r.data.advisor_name_or_email) || "").trim();
      const k = `${raw}|${autoId}`;
      if (!groups.has(k)) groups.set(k, { rawValue: raw, autoId, rowIndexes: [], allPast: true });
      const g = groups.get(k);
      g.rowIndexes.push(r.row_index);
      // A future-dated row always needs a user — free text is offered only for past rows.
      if (r.data.effective_mode !== "past") g.allPast = false;
    }
    return [...groups.values()].sort((a, b) => b.rowIndexes.length - a.rowIndexes.length);
  })();

  function changeAutoLinkedGroup(group, choice) {
    const patch = choice === KEEP_RAW
      ? { resolved_advisor_id: null, advisor_keep_text: true }
      : { resolved_advisor_id: choice, advisor_keep_text: false };
    setRowResolutions(prev => {
      const next = { ...prev };
      for (const idx of group.rowIndexes) next[idx] = { ...next[idx], ...patch };
      return next;
    });
  }

  function autoLinkedChoice(group) {
    const res = rowResolutions[group.rowIndexes[0]];
    if (res?.advisor_keep_text) return KEEP_RAW;
    return res?.resolved_advisor_id || group.autoId;
  }

  function userLabel(id) {
    const u = orgUsers.find(x => x.id === id);
    return u ? (u.full_name || u.email) : null;
  }

  // The meetings saved with their advisor as free text only (rows from the server's
  // free_text_advisor_rows), so the org can sort them out later.
  function handleExportFreeTextAdvisors() {
    const byIndex = new Map(rows.map(r => [r.row_index, r]));
    const wsData = [["שורה", "שם מוסד", "סמל מוסד", "תאריך", "שעת התחלה", "יועץ מבצע (כפי שנכתב בקובץ)", "סיבה"]];
    for (const f of submitResult.freeTextAdvisorRows) {
      const d = byIndex.get(f.row_index)?.data || {};
      wsData.push([
        f.row_index + 1,
        d.resolved_school_name || d.school_name || "",
        d.school_symbol || "",
        d.true_date || d.meeting_date || "",
        d.resolved_start_time || d.start_time || "",
        d.advisor_name_text || "",
        FREE_TEXT_REASON_LABELS[f.reason] || "",
      ]);
    }
    const ws = XLSX.utils.aoa_to_sheet(wsData);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, "יועץ כטקסט חופשי");
    XLSX.writeFile(wb, "פגישות_עם_יועץ_כטקסט_חופשי.xlsx");
  }

  // Exports every row that still has at least one unresolved problem (any type) — lets the
  // manager skip them now and handle/re-import separately later, per the user's request.
  function handleExportProblems() {
    const wsData = [["שורה", "שם מוסד", "סמל מוסד", "תאריך", "בעיות שלא טופלו"]];
    for (const r of remainingRows) {
      const unresolved = r.problems.filter(p => !isResolved(p.type, r.row_index, p.type === "unrecognized_participant_role" ? p.raw_value : undefined));
      wsData.push([
        r.row_index + 1,
        r.data.resolved_school_name || r.data.school_name || "",
        r.data.school_symbol || "",
        r.data.meeting_date || "",
        unresolved.map(p => `${PROBLEM_TITLES[p.type] || p.type}: ${p.detail}`).join(" | "),
      ]);
    }
    const ws = XLSX.utils.aoa_to_sheet(wsData);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, "בעיות");
    XLSX.writeFile(wb, "בעיות_ייבוא_פגישות.xlsx");
  }

  async function handleSubmit() {
    setSubmitting(true);
    setSubmitError(null);
    const payloadRows = rows.map(r => {
      const res = rowResolutions[r.row_index] || {};
      return {
        ...r.data,
        row_index: r.row_index,
        excluded: excludedRows.has(r.row_index),
        school_id: res.school_id ?? r.data.resolved_school_id ?? r.data.school_id ?? null,
        resolved_advisor_id: res.resolved_advisor_id !== undefined ? res.resolved_advisor_id : (r.data.resolved_advisor_id ?? null),
        advisor_keep_text: res.advisor_keep_text ?? false,
        academic_year_override: res.academic_year_override ?? r.data.academic_year_override ?? null,
        meeting_date_override: res.meeting_date_override ?? r.data.meeting_date_override ?? null,
        resolved_start_time_override: res.resolved_start_time_override ?? r.data.resolved_start_time_override ?? null,
        resolved_end_time_override: res.resolved_end_time_override ?? r.data.resolved_end_time_override ?? null,
        accept_mode_mismatch: res.accept_mode_mismatch ?? r.data.accept_mode_mismatch ?? false,
        accept_conflict: res.accept_conflict ?? r.data.accept_conflict ?? false,
        accept_duplicate: res.accept_duplicate ?? r.data.accept_duplicate ?? false,
        stage_scope: res.stage_scope ?? r.data.stage_scope_normalized ?? r.data.stage_scope ?? null,
        status_override: res.status_override ?? null,
        meeting_type_override: res.meeting_type_override ?? null,
        meeting_service_type_override: res.meeting_service_type_override ?? null,
        participant_role_overrides: res.participant_role_overrides ?? null,
      };
    });

    // Shared batch id across all chunks of this one logical import, so every meeting created
    // from this file (regardless of which chunk it landed in) is tagged together — this is
    // what makes it possible to look up "everything this import produced" later if needed.
    const importBatchId = crypto.randomUUID();
    const totals = { imported: 0, past: 0, future: 0, futureUnqueued: 0, errors: [], freeTextAdvisorRows: [] };
    setSubmitProgress({ done: 0, total: payloadRows.length });

    for (let i = 0; i < payloadRows.length; i += MEETING_IMPORT_CHUNK_SIZE) {
      const chunk = payloadRows.slice(i, i + MEETING_IMPORT_CHUNK_SIZE);
      try {
        const res = await axios.post(
          "/schools/meetings/import/commit",
          { mode, duration_priority: durationPriority, advisor_link_mode: advisorLinkMode, rows: chunk, import_batch_id: importBatchId },
          { timeout: 60000 }
        );
        totals.imported += res.data.imported || 0;
        totals.past += res.data.past || 0;
        totals.future += res.data.future || 0;
        totals.futureUnqueued += res.data.future_unqueued || 0;
        if (res.data.errors?.length) totals.errors.push(...res.data.errors);
        if (res.data.free_text_advisor_rows?.length) totals.freeTextAdvisorRows.push(...res.data.free_text_advisor_rows);
      } catch (e) {
        // Keep going to the next chunk rather than aborting the whole import — a transient
        // failure on one chunk shouldn't cost the rows in every other chunk their chance.
        const detail = e?.response?.data?.detail;
        const message = typeof detail === "string" ? detail : detail?.message;
        totals.errors.push(`שורות ${chunk[0]?.row_index}–${chunk[chunk.length - 1]?.row_index}: ${message || "הבקשה נכשלה — נסה לייבא שוב את השורות האלה"}`);
      }
      setSubmitProgress({ done: Math.min(i + MEETING_IMPORT_CHUNK_SIZE, payloadRows.length), total: payloadRows.length });
    }

    setSubmitResult(totals);
    setSubmitting(false);
    setSubmitProgress(null);
    // Future-mode meetings each queue an Outlook calendar-sync job (processed gradually, in the
    // background, server-side — see process_calendar_sync_queue) rather than syncing inline, so
    // open the tracking window now to show the user how that's progressing.
    if (totals.future > 0) openCalendarSync(importBatchId);
  }

  if (submitResult) {
    const hasErrors = submitResult.errors?.length > 0;
    const noneImported = submitResult.imported === 0;
    return (
      <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
        <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="import-done-title" onKeyDown={handleKeyDown}
          className="bg-white rounded-2xl shadow-2xl w-full max-w-md p-6 space-y-3">
          <h2 id="import-done-title" className="font-bold text-slate-800">
            {noneImported ? "הייבוא נכשל" : hasErrors ? "הייבוא הושלם חלקית" : "הייבוא הושלם"}
          </h2>
          {!noneImported && (
            <p className="text-sm text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">
              יובאו בהצלחה {submitResult.imported} פגישות ({submitResult.past} מהעבר, {submitResult.future} עתידיות)
            </p>
          )}
          {hasErrors && (
            <div role="alert" className="text-xs text-red-600 bg-red-50 rounded-lg px-3 py-2 max-h-32 overflow-y-auto space-y-1">
              <p className="font-semibold">{submitResult.errors.length} שורות לא יובאו:</p>
              {submitResult.errors.map((e, i) => <p key={i}>{e}</p>)}
            </div>
          )}
          {submitResult.futureUnqueued > 0 && (
            <p role="alert" className="text-xs text-amber-700 bg-amber-50 rounded-lg px-3 py-2">
              {submitResult.futureUnqueued} מתוך הפגישות העתידיות יובאו למערכת אך לא ישויכו ליומן Outlook — לא נמצא עבורן יועץ מתאים. ניתן לשייך יועץ ידנית בכרטיס הפגישה.
            </p>
          )}
          {submitResult.freeTextAdvisorRows?.length > 0 && (
            <div className="text-xs text-slate-600 bg-slate-50 rounded-lg px-3 py-2 space-y-2">
              <p>{submitResult.freeTextAdvisorRows.length} פגישות נשמרו עם "יועץ מבצע" כטקסט חופשי, ללא שיוך למשתמש.</p>
              <button type="button" onClick={handleExportFreeTextAdvisors}
                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-green-50 text-green-700 border border-green-200 hover:bg-green-100">
                הורד אקסל — פגישות עם יועץ כטקסט חופשי
              </button>
            </div>
          )}
          <button type="button" onClick={() => onSubmit(submitResult)} className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700">
            סגור
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="import-problems-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl max-h-[85vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="import-problems-title" className="font-bold text-slate-800">בדיקת שורות לייבוא</h2>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-2.5 text-sm">
          <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">מוכן לייבוא: {okCount} שורות</p>
          {allClear && problemRows.length > 0 && (
            <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">כל הבעיות טופלו או הוסרו — ניתן להמשיך ✓</p>
          )}
          {!allClear && (
            <p className="text-slate-600">נותרו <b className="text-slate-800">{remainingRows.length}</b> שורות עם בעיות לטיפול.</p>
          )}

          {unresolvedSchoolNotFoundRows.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                {unresolvedSchoolNotFoundRows.length} שורות עם בית ספר שאינו ברשימת הלקוחות. אפשר למצוא את כולם במאגר בתי הספר לפי הסמל, והפגישות יירשמו בכרטיס שלהם (בלי להוסיף אותם לרשימת הלקוחות):
              </p>
              <div className="flex items-center gap-2 flex-wrap">
                <button type="button" onClick={handleBulkCreateHistorical} disabled={bulkHistoricalBusy}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                  {bulkHistoricalBusy ? "מחפש במאגר..." : `קח את בתי הספר מהמאגר (${unresolvedSchoolNotFoundRows.length})`}
                </button>
                <button type="button" onClick={handleBulkSkipSchoolNotFound}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 hover:bg-slate-50">
                  דלג על כל בתי הספר הלא-מזוהים ({unresolvedSchoolNotFoundRows.length})
                </button>
              </div>
              {bulkHistoricalError && <p role="alert" className="text-xs text-red-600">{bulkHistoricalError}</p>}
            </div>
          )}

          {unresolvedConflictRows.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                {unresolvedConflictRows.length} שורות מתנגשות עם מופע קיים ביומן ה-Outlook של היועץ — אפשר לכלול את כולן בבת אחת אם זו כוונת הארגון:
              </p>
              <button type="button" onClick={handleBulkAcceptConflicts}
                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                כלול את כל הפגישות המתנגשות ({unresolvedConflictRows.length})
              </button>
            </div>
          )}

          {unrecognizedGroups.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                מיפוי ערכים לא מזוהים — כל ערך ממופה פעם אחת וחל על כל השורות איתו:
              </p>
              {unrecognizedGroups.map(g => {
                const suggestion = g.cfg.normalize(g.rawValue);
                return (
                  <div key={`${g.type}|${g.rawValue}`} className="flex items-center gap-2 flex-wrap bg-white rounded-lg border border-amber-100 px-2.5 py-1.5">
                    <span className="text-xs text-slate-500">{g.cfg.label}:</span>
                    <b className="text-xs text-slate-800">"{g.rawValue}"</b>
                    <span className="text-xs text-slate-400">({g.rowIndexes.length} שורות)</span>
                    <select aria-label={`מיפוי הערך ${g.rawValue}`} defaultValue={suggestion || ""}
                      onChange={e => mapUnrecognizedValue(g, e.target.value)}
                      className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white mr-auto">
                      <option value="" disabled>בחר קטגוריה...</option>
                      {g.cfg.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      <option value={KEEP_RAW}>השאר כטקסט חופשי ("{g.rawValue}")</option>
                    </select>
                  </div>
                );
              })}
            </div>
          )}

          {autoLinkedGroups.length > 0 && (
            <details className="border border-slate-200 bg-slate-50/60 rounded-xl p-3">
              <summary className="text-xs text-slate-700 cursor-pointer">
                יועצים שזוהו אוטומטית: {autoLinkedGroups.reduce((n, g) => n + g.rowIndexes.length, 0)} פגישות שויכו ל-{new Set(autoLinkedGroups.map(g => g.autoId)).size} משתמשים (לחץ לצפייה ולשינוי)
              </summary>
              <div className="space-y-1.5 mt-2">
                {autoLinkedGroups.map(g => (
                  <div key={`${g.rawValue}|${g.autoId}`} className="flex items-center gap-2 flex-wrap bg-white rounded-lg border border-slate-100 px-2.5 py-1.5">
                    <b className="text-xs text-slate-800">"{g.rawValue}"</b>
                    <span aria-hidden="true" className="text-xs text-slate-400">←</span>
                    <span className="text-xs text-slate-400">({g.rowIndexes.length} שורות)</span>
                    <select aria-label={`המשתמש המשויך ליועץ ${g.rawValue}`} value={autoLinkedChoice(g)}
                      onChange={e => changeAutoLinkedGroup(g, e.target.value)}
                      className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 bg-white mr-auto">
                      {orgUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                      {!orgUsers.some(u => u.id === g.autoId) && <option value={g.autoId}>{g.rawValue}</option>}
                      {mode === "past" && g.allPast && <option value={KEEP_RAW}>שמור כטקסט חופשי ("{g.rawValue}")</option>}
                    </select>
                  </div>
                ))}
              </div>
            </details>
          )}

          {advisorGroups.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                יועצים שלא זוהו — כל שם ממופה פעם אחת וחל על כל השורות שלו:
              </p>
              {keepTextAdvisorGroups.length > 0 && (
                <button type="button" onClick={() => mapAdvisorGroups(keepTextAdvisorGroups, KEEP_RAW)}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 bg-white hover:bg-slate-50">
                  שמור את כל היועצים שלא זוהו כטקסט חופשי ({keepTextAdvisorGroups.reduce((n, g) => n + g.unresolvedCount, 0)} שורות)
                </button>
              )}
              {advisorGroups.map(g => {
                const suggestion = g.suggestedId ? userLabel(g.suggestedId) : null;
                return (
                  <div key={`${g.type}|${g.rawValue}`} className="flex items-center gap-2 flex-wrap bg-white rounded-lg border border-amber-100 px-2.5 py-1.5">
                    <span className="text-xs text-slate-500">יועץ מבצע:</span>
                    <b className="text-xs text-slate-800">"{g.rawValue || "ריק"}"</b>
                    <span className="text-xs text-slate-400">({g.rowIndexes.length} שורות)</span>
                    {suggestion && (
                      <button type="button" onClick={() => mapAdvisorGroups([g], g.suggestedId)}
                        className="text-xs px-2 py-1 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                        אולי: {suggestion} — שייך
                      </button>
                    )}
                    <select aria-label={`בחר משתמש עבור היועץ ${g.rawValue}`} defaultValue=""
                      onChange={e => mapAdvisorGroups([g], e.target.value)}
                      className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white mr-auto">
                      <option value="" disabled>בחר משתמש...</option>
                      {orgUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                      {g.type === "advisor_unmatched_past" && <option value={KEEP_RAW}>שמור כטקסט חופשי ("{g.rawValue}")</option>}
                    </select>
                  </div>
                );
              })}
            </div>
          )}

          {participantRoleGroups.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                מיפוי תפקידי משתתפים לא מזוהים — לכל בית ספר אפשרויות משלו, לפי אנשי הקשר המוגדרים בכרטיס שלו:
              </p>
              {participantRoleGroups.map(g => (
                <div key={`${g.schoolId}|${g.rawValue}`} className="flex items-center gap-2 flex-wrap bg-white rounded-lg border border-amber-100 px-2.5 py-1.5">
                  <span className="text-xs text-slate-500">תפקיד משתתף ({g.schoolName}):</span>
                  <b className="text-xs text-slate-800">"{g.rawValue}"</b>
                  <span className="text-xs text-slate-400">({g.rowIndexes.length} שורות)</span>
                  <select aria-label={`מיפוי תפקיד המשתתף ${g.rawValue} עבור ${g.schoolName}`} defaultValue=""
                    onChange={e => mapParticipantRoleValue(g, e.target.value)}
                    className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white mr-auto">
                    <option value="" disabled>בחר איש קשר...</option>
                    {g.options.map(o => <option key={o.key} value={o.key}>{o.label} — {o.name}</option>)}
                    <option value={IGNORE_PARTICIPANT_ROLE}>התעלם מערך זה (אל תוסיף משתתף)</option>
                  </select>
                </div>
              ))}
            </div>
          )}

          {problemRows.map(r => {
            const isExcluded = excludedRows.has(r.row_index);
            const isRowClear = isExcluded || rowUnresolvedCount(r) === 0;
            return (
              <div key={r.row_index} className={`border rounded-xl p-3 ${isExcluded ? "border-slate-100 bg-slate-50 opacity-60" : isRowClear ? "border-emerald-200 bg-emerald-50/40" : "border-amber-200 bg-amber-50/40"}`}>
                <div className="flex items-center justify-between gap-2 mb-2">
                  <span className="flex items-center gap-2 text-sm">
                    <span aria-hidden="true" className={`inline-flex items-center justify-center w-5 h-5 rounded-full text-xs font-bold ${isRowClear ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-600"}`}>
                      {isRowClear ? "✓" : "✕"}
                    </span>
                    <b className="text-slate-800">שורה {r.row_index + 1}</b>
                    <span className="text-slate-400 text-xs">
                      {r.data.resolved_school_name || r.data.school_name || ""} {r.data.school_symbol ? `(סמל ${r.data.school_symbol})` : ""} {r.data.meeting_date ? `· ${r.data.meeting_date}` : ""}
                    </span>
                  </span>
                  <button type="button" onClick={() => toggleExcluded(r.row_index)} className="text-xs text-slate-400 hover:text-red-600">
                    {isExcluded ? "בטל הסרה" : "הסר שורה"}
                  </button>
                </div>

                {!isExcluded && (
                  <div className="space-y-2">
                    {r.problems.map((p, i) => {
                      const done = isResolved(p.type, r.row_index, p.type === "unrecognized_participant_role" ? p.raw_value : undefined);
                      if (done) {
                        return (
                          <div key={i} className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                            <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                            <span className="text-xs text-emerald-800">{PROBLEM_TITLES[p.type] || p.type} — טופל</span>
                          </div>
                        );
                      }
                      return (
                        <div key={i} className="bg-white rounded-lg border border-amber-100 p-2.5 space-y-1.5">
                          <p className="text-xs text-slate-700"><b>{PROBLEM_TITLES[p.type] || p.type}:</b> {p.detail}</p>

                          {p.type === "school_not_found" && (
                            quickAddOpenFor === r.row_index ? (
                              <QuickAddSchoolForm
                                row={r} orgUsers={orgUsers} academicYear={academicYear}
                                onCreated={(schoolId) => { setRowField(r.row_index, { school_id: schoolId }); markResolved("school_not_found", r.row_index); setQuickAddOpenFor(null); }}
                                onCancel={() => setQuickAddOpenFor(null)}
                              />
                            ) : (
                              <button type="button" onClick={() => setQuickAddOpenFor(r.row_index)}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                                הוסף בית ספר חדש
                              </button>
                            )
                          )}

                          {p.type === "invalid_date" && (
                            <InvalidDateFix rowIndex={r.row_index}
                              onConfirm={(iso) => { setRowField(r.row_index, { meeting_date_override: iso }); markResolved("invalid_date", r.row_index); }} />
                          )}

                          {p.type === "invalid_time_start" && (
                            <InvalidTimeFix rowIndex={r.row_index} fieldKey="start"
                              onConfirm={(hhmm) => { setRowField(r.row_index, { resolved_start_time_override: hhmm }); markResolved("invalid_time_start", r.row_index); }} />
                          )}

                          {p.type === "invalid_time_end" && (
                            <InvalidTimeFix rowIndex={r.row_index} fieldKey="end"
                              onConfirm={(hhmm) => { setRowField(r.row_index, { resolved_end_time_override: hhmm }); markResolved("invalid_time_end", r.row_index); }} />
                          )}

                          {p.type === "academic_year_out_of_range" && (
                            <button type="button"
                              onClick={() => { setRowField(r.row_index, { academic_year_override: ACADEMIC_YEARS[0] }); markResolved("academic_year_out_of_range", r.row_index); }}
                              className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                              לכלול ולשייך ל{ACADEMIC_YEARS[0]}
                            </button>
                          )}

                          {p.type === "mode_date_mismatch" && (
                            <button type="button"
                              onClick={() => { setRowField(r.row_index, { accept_mode_mismatch: true }); markResolved("mode_date_mismatch", r.row_index); }}
                              className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                              לכלול כפי שהוא
                            </button>
                          )}

                          {ADVISOR_PROBLEM_TYPES.has(p.type) && (
                            <p className="text-[11px] text-slate-400">יש לבחור משתמש בסקשן "יועצים שלא זוהו" למעלה.</p>
                          )}

                          {p.type === "stage_scope_ambiguous" && (
                            <select aria-label="בחר היקף פגישה" defaultValue=""
                              onChange={e => { if (!e.target.value) return; setRowField(r.row_index, { stage_scope: e.target.value }); markResolved("stage_scope_ambiguous", r.row_index); }}
                              className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                              <option value="" disabled>בחר...</option>
                              {STAGE_SCOPE_OPTIONS.map(s => <option key={s.value} value={s.value}>{s.label}</option>)}
                            </select>
                          )}

                          {p.type === "calendar_conflict" && (
                            <button type="button"
                              onClick={() => { setRowField(r.row_index, { accept_conflict: true }); markResolved("calendar_conflict", r.row_index); }}
                              className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                              לכלול למרות ההתנגשות
                            </button>
                          )}

                          {p.type === "possible_duplicate" && (
                            <button type="button"
                              onClick={() => { setRowField(r.row_index, { accept_duplicate: true }); markResolved("possible_duplicate", r.row_index); }}
                              className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                              לייבא בכל זאת
                            </button>
                          )}

                          {UNRECOGNIZED_FIELD_CONFIG[p.type] && (
                            <p className="text-[11px] text-slate-400">יש למפות את הערך בסקשן "מיפוי ערכים לא מזוהים" למעלה.</p>
                          )}
                          {p.type === "unrecognized_participant_role" && (
                            <p className="text-[11px] text-slate-400">יש למפות את התפקיד בסקשן "מיפוי תפקידי משתתפים לא מזוהים" למעלה.</p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}

          {submitError && <p role="alert" className="text-red-600 bg-red-50 rounded-lg px-3 py-2">{submitError}</p>}
        </div>

        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100 flex-wrap">
          <div className="flex items-center gap-2">
            <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
            {!allClear && (
              <button type="button" onClick={handleExportProblems}
                className="text-sm px-4 py-2 rounded-xl font-medium bg-green-50 text-green-700 border border-green-200 hover:bg-green-100">
                ייצוא הבעיות לאקסל
              </button>
            )}
          </div>
          <div className="flex flex-col items-end gap-1">
            {!allClear && <span className="text-xs text-slate-500">יש לטפל בכל הבעיות או להסיר את השורות הבעייתיות כדי להמשיך</span>}
            <button type="button" onClick={handleSubmit} disabled={submitting || !allClear}
              className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40 disabled:cursor-not-allowed">
              {submitting
                ? (submitProgress && submitProgress.total > MEETING_IMPORT_CHUNK_SIZE
                    ? `מייבא... ${submitProgress.done} / ${submitProgress.total}`
                    : "מייבא...")
                : `ייבא ${rows.length - excludedRows.size} שורות`}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
