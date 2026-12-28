import { useRef, useState } from "react";
import axios from "axios";
import * as XLSX from "xlsx";
import { ImportMappingModal } from "../ImportMappingModal";
import { SchoolImportProblemsModal } from "../SchoolImportProblemsModal";
import { DEFAULT_ACADEMIC_YEAR } from "../../constants/academicYears";
import { slotsForSchool } from "../meetings/meetingCoordinatorSlots";
import { matchMinistryStage, stageSuggestionForMinistryStage } from "../../constants/ministryStages";
import { DISTRICT_OPTIONS } from "../../constants/clientEntities";
import { CLIENT_STATUS_OPTIONS, FUNDING_METHOD_OPTIONS, SERVICE_TYPE_OPTIONS } from "../admin/schoolFieldColumns";
import { PROFILE_SELECT_KEYS, isValidFoundedYear, matchProfileSelect } from "../../constants/schoolProfileFields";
import { GRADE_LEVEL_OPTIONS } from "../../constants/gradeLevels";
import {
  IMPORT_FIELD_CONFIG, IMPORT_LAYOUT, SCHOOL_STAGE_OPTIONS, SECTOR_OPTIONS, SERVICE_TYPE_TABS, STUDY_DAY_OPTIONS,
  SUPERVISION_OPTIONS, activeServiceTypes, buildUserMatchIndex, isBlankOrError, isEmptyImportValue,
  matchClientStatus, matchDistrict, matchFinanceSoftware, matchGradeLevels, matchMeetingAllocation, matchMeetingDuration,
  matchOrderAmount, matchOrderMethod,
  matchSector, matchServiceType, matchStage, matchStudyDays, matchSupervision, normalizeImportedPhone,
  resolveAdvisorCell, resolveCoordinator, accessRestriction, accessSpecFromFixed, resolveAccessCell,
} from "./schoolImportConfig";
import { existingSchoolPatch } from "./existingSchoolCompare";
import { ContactChangeMeetingsModal, applyContactChangeDecisions, previewContactChange } from "../meetings/ContactChangeMeetingsModal";

const surface = (name) => ({ headers: { "X-Client-Surface": name } });
const FIELD_LABELS = { ...Object.fromEntries(IMPORT_FIELD_CONFIG.map(f => [f.key, f.label])), name: "שם בית ספר" };

// "ייבוא מאקסל" of schools — the same flow from ניהול → בתי ספר and from the home screen's
// "+ הוסף בית ספר": file → mapping window → problems window (incl. the "עכשיו בכרטיס ↔ בקובץ" choice
// for a school that already exists) → one request per school. Needs can_add_school + can_import_schools.
// `isStaff` (owner/manager): the year's "פרטי ליווי" and advisors are written as before; an advisor's
// new school carries them in POST /schools/ `onboarding` (one request — never a half-saved school),
// and an existing school is updated only where the preview allows (`edit_mode`).
// Returns the hidden file input + windows (`elements`) and the result card (`resultCard`) to render.
export function useSchoolImport({ isStaff, canInviteUsers = false, onImported, onReopenChooser }) {
  const importRef = useRef(null);
  const [users, setUsers] = useState([]);
  const [importResult, setImportResult] = useState(null);
  const [importing, setImporting] = useState(false);
  const [importMappingData, setImportMappingData] = useState(null);
  const [importProgressMsg, setImportProgressMsg] = useState("");
  // Pending interactive-resolution state: { rows: [planRow, ...] }. While set, the problems window
  // is shown and blocks the commit until every row is either fully resolved or excluded.
  const [importPlan, setImportPlan] = useState(null);
  // The last import's file + mapping, so the problems window's "חזרה" reopens the mapping as it was.
  const [lastImportMapping, setLastImportMapping] = useState(null);
  // A direct update that takes a contact's email off a card still invited to a future meeting asks
  // first, school by school (the same window as the card): { items, schoolName, resolve }.
  const [contactAsk, setContactAsk] = useState(null);
  const askContactChange = (items, schoolName) => new Promise(resolve => setContactAsk({ items, schoolName, resolve }));

  // The org's users with email + work phone, for matching the file's advisor cells.
  async function loadImportUsers() {
    if (users.length > 0) return users;
    try {
      const res = await axios.get("/schools/import/users");
      const list = Array.isArray(res.data) ? res.data : [];
      setUsers(list);
      return list;
    } catch {
      return [];
    }
  }

  // Opens the file picker; closing it without a file brings the add-school window back.
  function startImport() {
    const input = importRef.current;
    if (!input) return;
    if (onReopenChooser) input.addEventListener("cancel", () => onReopenChooser(), { once: true });
    input.click();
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
      "service_type", "client_status", "order_method", "order_amount_gefen", "access",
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
        loadImportUsers();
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
    // "tokens": each unrecognized value is asked once in the problems window, for every row it is in.
    order_method:    { label: "אמצעי הזמנה", target: "yearAdmin", match: matchOrderMethod, kind: "tokens", options: () => FUNDING_METHOD_OPTIONS },
    order_amount_gefen: { label: "מחיר כולל מע\"מ", target: "yearAdmin", match: matchOrderAmount, kind: "number" },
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
    let accessRaw = "";
    let fixedAccess;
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
      if (f.key === "access") {
        if (raw) accessRaw = raw;
        else if (fixed.access !== undefined && fixed.access !== null) fixedAccess = fixed.access;
        return;
      }
      if (!raw && hasFixed(f.key)) {
        const v = fixed[f.key];
        if (f.key === "finance_software") fixedFinance = v;
        else if (IMPORT_ADVISOR_KEYS[f.key]) fixedAdvisors[IMPORT_ADVISOR_KEYS[f.key]] = v;
        else if (f.key === "order_method") yearAdmin.order_method = Array.isArray(v) ? v : [v];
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
      if (res.otherText) bucket[`${key}_other_text`] = res.otherText;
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
    // "גישה": the cell, else the fixed value, else nothing (= everyone for a new school). Its users
    // ride on the advisor-name machinery as type "access", so an unknown name is asked the same way.
    const accessRes = accessRaw ? resolveAccessCell(accessRaw, idx)
      : fixedAccess !== undefined ? { ...accessSpecFromFixed(fixedAccess), problems: [] }
      : { spec: null, ids: [], problems: [] };
    const access = accessRes.spec;
    advisorBase.access = accessRes.ids;
    advisorProblems.access = accessRes.problems.map(p => ({ ...p, type: "access", typeLabel: "גישה" }));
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
    // A school the importer may not see / update: the row can only be removed from the import.
    if (duplicateSymbol && (duplicateSymbol.noAccess || !duplicateSymbol.editMode)) {
      // Nothing else of the row is asked (no ליווי, coordinators or advisors) — it can't be imported.
      return {
        rowIndex: i, excelRow: i + 2, school, yearAdmin: {}, coordinatorRawBySlot: {}, coordinators: {}, requiredSlots: [],
        generalNotes, fieldIssues: [], advisorRaw, advisorBase: { gefen: [], current: [], district: [] }, advisorProblems: {},
        requiredTypes: [], problems: [{ kind: "duplicate_locked" }], duplicateSymbol, contactView, fixedCoordinatorRoles: {},
        name: school.name || school.symbol || "", symbol: school.symbol || "",
      };
    }
    if (!knownName || !school.symbol) problems.push({ kind: "missing_identity" });
    if (duplicateSymbol) problems.push({ kind: "duplicate_symbol", existing: duplicateSymbol });
    for (const cp of coordinatorProblems) {
      problems.push({ kind: "coordinator_issue", slot: cp.slot, suggestedRole: cp.suggestedRole, suggestedName: cp.suggestedName, raw: cp.raw });
    }
    if (financeSoftware.status === "none") problems.push({ kind: "finance_software_issue", raw: financeSoftwareRaw });
    for (const fi of fieldIssues) problems.push({ kind: "field_issue", field: fi.field });
    for (const t of ["gefen", "current", "district", "access"]) problems.push(...advisorProblems[t]);
    for (const t of requiredTypes) {
      if (advisorBase[t].length === 0 && advisorProblems[t].length === 0) {
        problems.push({ kind: "advisor_missing_required", type: t, typeLabel: SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t });
      }
    }

    return {
      rowIndex: i, excelRow: i + 2,
      school, yearAdmin, coordinatorRawBySlot, coordinators, requiredSlots, generalNotes,
      financeSoftwareRaw, financeSoftwareIssue: financeSoftware.status === "none",
      fieldIssues, advisorRaw, advisorBase, advisorProblems, requiredTypes, problems, duplicateSymbol, access,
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
      access: planRow.access ? { ...planRow.access, ids: [...(planRow.advisorBase.access || [])] } : null,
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
    // The import needs the org's users to match advisor cells by name/email/phone.
    setImportProgressMsg("טוען משתמשים...");
    const userList = await loadImportUsers();
    setImportProgressMsg("");
    const idx = buildUserMatchIndex(userList);
    // An existing client or a recycle-bin school of the symbol (from the server — never only
    // what this tab happens to have loaded). `noAccess`: the importer can't see it — nothing of it
    // is known here; `editMode`: direct | request (an update request) | null (may not update it).
    const existingBySymbol = new Map(
      Object.entries(preview)
        .filter(([, p]) => p.match === "client" || p.match === "recycle")
        .map(([sym, p]) => [sym, {
          id: p.school_id, name: p.school_name, status: p.match === "recycle" ? "pending_deletion" : "active",
          noAccess: !!p.no_access, editMode: p.edit_mode || null, current: p.current || null,
        }])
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

  // Write phase — shared by the fast path and the modal's "onCommit". Each row carries `final` =
  // { school, yearAdmin, advisorIdsByType } (baseFinal() or the problems window), and for a school
  // that already exists also { existingSchoolId, editMode, current, updateItems } — only the items
  // the user ticked in "עכשיו בכרטיס ↔ בקובץ" are written.
  async function commitSchoolImport(resolvedRows) {
    setImportPlan(null);
    setImporting(true);
    setImportResult(null);
    let imported = 0;
    let updated = 0;
    let requested = 0;
    let unchanged = 0;
    const errors = [];
    const errText = (err) => {
      const rawDetail = err?.response?.data?.detail;
      if (typeof rawDetail === "string") return rawDetail;
      // A 422 lists the fields the server refused — name them in Hebrew.
      if (Array.isArray(rawDetail) && rawDetail.length) {
        return rawDetail.map(d => {
          const field = [...(d?.loc || [])].reverse().find(p => typeof p === "string" && p !== "body") || "";
          const label = FIELD_LABELS[field] || field || "פרט";
          return d?.type === "missing" ? `חסר ${label}` : `${label} לא תקין`;
        }).join(", ");
      }
      return rawDetail?.message || (err?.response ? "שגיאה לא ידועה" : "אין חיבור לשרת — נסו שוב");
    };
    for (let n = 0; n < resolvedRows.length; n++) {
      const r = resolvedRows[n];
      setImportProgressMsg(`מייבא... ${n + 1} / ${resolvedRows.length}`);
      if (r.final.existingSchoolId) {
        const outcome = await updateExistingSchool(r, errors, errText);
        if (outcome === "updated") updated++;
        else if (outcome === "unchanged") unchanged++;
        else if (outcome === "requested") requested++;
        continue;
      }
      const school = { ...r.final.school };
      const advisorIds = r.final.advisorIdsByType || {};
      // "גישה" from the file / the fixed value; nothing chosen = everyone (decided 2026-12-28 — it
      // used to be only the accompanying advisors). Always sent, so a directory copy gets it too.
      school.restrict_access_to = accessRestriction(r.final.access,
        [...(advisorIds.gefen || []), ...(advisorIds.current || []), ...(advisorIds.district || [])]);
      if (school.founded_year == null) delete school.founded_year;
      // Always: the server turns the org's directory copy into the client only when one exists —
      // also for a symbol typed in the problems modal, which the preview never saw.
      school.use_directory_copy = true;
      // A row without a name (left to "השלם מהמאגר") of a school the org already has: the card's own
      // name — "השלם מהמאגר" fills only a school the org never opened (2026-12-27: 38 rows refused).
      if (!String(school.name || "").trim() && r.name) school.name = r.name;
      if (r.fillFromDirectory) school.fill_from_directory = true;
      const missingCoordinatorSlots = (r.requiredSlots || []).some(slot => !school.meeting_coordinators?.[slot]);
      const hasName = school.name || r.useDirectoryCopy || (r.fillFromDirectory && r.directoryMatch === "directory_only");
      if (!hasName || !school.symbol || missingCoordinatorSlots) {
        errors.push(`שורה ${r.excelRow}: חסרים פרטי חובה (שם / סמל / מתאם פגישות) — לא יובאה`);
        continue;
      }
      const yearAdmin = Object.fromEntries(Object.entries(r.final.yearAdmin || {}).filter(([, v]) => !isEmptyImportValue(v)));
      if (!isStaff) {
        // An advisor: "פרטי ליווי" go with the add itself (as in a manual add), so the server checks
        // the mandatory fields and a school is never left half-saved.
        school.onboarding = { ...yearAdmin, typed_advisors: { gefen: advisorIds.gefen || [], current: advisorIds.current || [], district: advisorIds.district || [] } };
      }
      let newId;
      try {
        const res = await axios.post("/schools/", school, surface("import"));
        newId = res.data.id;
        imported++;
      } catch (err) {
        errors.push(`שורה ${r.excelRow} (${school.name || r.name}): ${errText(err)}`);
        continue;
      }
      if (isStaff) {
        if (Object.keys(yearAdmin).length) {
          try {
            await axios.put(`/schools/${newId}/year-admin-data`, yearAdmin, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("import") });
          } catch {
            errors.push(`שורה ${r.excelRow} (${school.name}): שמירת פרטי הליווי (סוג שירות / סטטוס / הקצאות / אמצעי הזמנה / מחיר) נכשלה`);
          }
        }
        await assignAdvisors(newId, advisorIds, r, school.name, errors);
      }
      await addGeneralNote(newId, r, school.name, errors);
    }
    setImportProgressMsg("");
    setImporting(false);
    setImportResult({ imported, updated, requested, unchanged, errors });
    if (imported > 0 || updated > 0) onImported?.();
  }

  async function assignAdvisors(schoolId, advisorIds, r, name, errors) {
    for (const t of ["gefen", "current", "district"]) {
      for (const advisorId of (advisorIds[t] || [])) {
        try {
          await axios.post(`/schools/${schoolId}/advisors/${t}`, { advisor_id: advisorId }, surface("import"));
        } catch {
          const label = SERVICE_TYPE_TABS.find(s => s.key === t)?.label || t;
          errors.push(`שורה ${r.excelRow} (${name}): שיוך יועץ ${label} נכשל`);
        }
      }
    }
  }

  async function addGeneralNote(schoolId, r, name, errors) {
    const notes = String(r.generalNotes || "").trim();
    if (!notes) return;
    try {
      await axios.post(`/schools/${schoolId}/notes`, { note_type: "general", content: notes, imported_from_excel: true });
    } catch {
      errors.push(`שורה ${r.excelRow} (${name}): שמירת ההערה הכללית נכשלה`);
    }
  }

  // A school that already exists: only the ticked items. "request" = one update request with the
  // card fields (year details / advisors are never part of one). Returns updated | requested |
  // unchanged (nothing ticked — not an error) | null (failed; the error is listed).
  async function updateExistingSchool(r, errors, errText) {
    const { existingSchoolId: id, editMode, current, updateItems = [] } = r.final;
    const name = current?.school?.name || r.duplicateSymbol?.name || r.name;
    if (!updateItems.length) return "unchanged";
    const patch = existingSchoolPatch(r.final, updateItems);
    if (editMode === "request") {
      let outcome = null;
      if (Object.keys(patch.school).length) {
        try {
          await axios.post(`/schools/${id}/update-requests`, { proposed_changes: patch.school });
          outcome = "requested";
        } catch (err) {
          errors.push(`שורה ${r.excelRow} (${name}): בקשת העדכון לא נשלחה — ${errText(err)}`);
        }
      }
      // A general note is added, never replaces anything — no approval needed.
      if (patch.note) {
        await addGeneralNote(id, r, name, errors);
        outcome = outcome || "updated";
      }
      return outcome;
    }
    let changed = false;
    let contactDecisions = null;
    if (Object.keys(patch.school).some(k => k.endsWith("_email"))) {
      const affected = await previewContactChange(id, patch.school);
      if (affected.length) {
        contactDecisions = await askContactChange(affected, name);
        if (contactDecisions === null) {
          errors.push(`שורה ${r.excelRow} (${name}): לא עודכן — בחרת "ביטול שינויים" בחלון הפגישות`);
          return null;
        }
      }
    }
    if (Object.keys(patch.school).length) {
      try {
        await axios.put(`/schools/${id}`, { name, ...patch.school }, surface("import"));
        changed = true;
        const decisionsError = await applyContactChangeDecisions(id, contactDecisions);
        if (decisionsError) errors.push(`שורה ${r.excelRow} (${name}): ${decisionsError}`);
      } catch (err) {
        errors.push(`שורה ${r.excelRow} (${name}): ${errText(err)}`);
        return null;
      }
    }
    if (Object.keys(patch.year).length) {
      try {
        await axios.put(`/schools/${id}/year-admin-data`, patch.year, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...surface("import") });
        changed = true;
      } catch {
        errors.push(`שורה ${r.excelRow} (${name}): שמירת פרטי הליווי (סוג שירות / סטטוס / הקצאות / אמצעי הזמנה / מחיר) נכשלה`);
      }
    }
    if (Object.values(patch.advisors).some(ids => ids.length)) {
      await assignAdvisors(id, patch.advisors, r, name, errors);
      changed = true;
    }
    if (patch.note) {
      await addGeneralNote(id, r, name, errors);
      changed = true;
    }
    return changed ? "updated" : null;
  }

  const elements = (
    <>
      <input ref={importRef} type="file" accept=".xlsx,.xls" className="hidden" onChange={handleImport} aria-label="ייבוא בתי ספר מאקסל" />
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
          onBack={() => { setImportMappingData(null); onReopenChooser?.(); }}
          onCancel={() => setImportMappingData(null)}
        />
      )}
      {importPlan && (
        <SchoolImportProblemsModal
          rows={importPlan.rows}
          users={users}
          isStaff={isStaff}
          canInviteUsers={canInviteUsers}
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
      {contactAsk && (
        <ContactChangeMeetingsModal
          items={contactAsk.items}
          schoolName={contactAsk.schoolName}
          confirmLabel="המשך בייבוא"
          cancelHint="בית הספר הזה לא יעודכן, והייבוא ממשיך לשאר."
          onConfirm={decisions => { contactAsk.resolve(decisions); setContactAsk(null); }}
          onCancel={() => { contactAsk.resolve(null); setContactAsk(null); }}
        />
      )}
    </>
  );

  const resultCard = importResult && (() => {
    const { imported = 0, updated = 0, requested = 0, unchanged = 0, errors = [] } = importResult;
    const parts = [
      imported > 0 && `נוספו ${imported} בתי ספר`,
      updated > 0 && `עודכנו ${updated} בתי ספר`,
      requested > 0 && `נשלחו ${requested} בקשות עדכון לאישור`,
      unchanged > 0 && `${unchanged} בתי ספר קיימים נשארו ללא שינוי`,
    ].filter(Boolean);
    return (
      <div role="status" className={`glass-card rounded-xl p-4 mb-4 border ${errors.length > 0 ? "border-orange-200" : "border-green-200"}`}>
        <div className="flex items-start justify-between gap-3">
          <p className="font-medium text-slate-800 text-sm">
            {parts.length ? parts.join(" · ") : "לא יובאו בתי ספר"}
            {errors.length > 0 && ` · ${errors.length} שגיאות`}
          </p>
          <button type="button" onClick={() => setImportResult(null)} aria-label="סגור את תוצאות הייבוא" className="text-slate-400 hover:text-slate-600">✕</button>
        </div>
        {errors.length > 0 && (
          <div role="alert">
            {errors.map((e, i) => <p key={i} className="text-red-500 text-xs mt-1">{e}</p>)}
          </div>
        )}
      </div>
    );
  })();

  return {
    startImport, downloadTemplate: downloadSchoolImportTemplate, importing, importProgressMsg,
    elements, resultCard,
  };
}
