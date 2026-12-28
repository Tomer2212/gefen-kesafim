// "ייבוא מאקסל" — a row whose school already exists: what the file would change on its card,
// shown as "עכשיו בכרטיס ↔ בקובץ" with a checkbox per item (decided 2026-12-25: the importer picks
// exactly what to update). One module for the problems window (what is shown) and useSchoolImport
// (what is written), so the two always agree. An empty cell in the file never changes anything.
import { SLOT_LABELS } from "../meetings/meetingCoordinatorSlots";
import { CLIENT_STATUS_OPTIONS, FINANCE_SOFTWARE_OPTIONS, FUNDING_METHOD_OPTIONS, SERVICE_TYPE_OPTIONS, optionLabel } from "../admin/schoolFieldColumns";
import { IMPORT_FIELD_CONFIG, SCHOOL_STAGE_OPTIONS, SERVICE_TYPE_TABS, STUDY_DAY_OPTIONS, accessRestriction, isEmptyImportValue } from "./schoolImportConfig";

const LABELS = Object.fromEntries(IMPORT_FIELD_CONFIG.map(f => [f.key, f.label]));
const YEAR_KEYS = [
  "service_type", "client_status", "order_method", "order_amount_gefen",
  ...["gefen", "current", "district"].flatMap(t => [`meeting_allocation_${t}`, `meeting_duration_${t}`]),
];
// Card columns the comparison never offers: identity, internal flags, and what other fields carry.
const SKIP_SCHOOL_KEYS = new Set([
  "symbol", "meeting_coordinator", "meeting_coordinators", "restrict_access_to", "use_directory_copy",
  "fill_from_directory", "advisor_pending_types", "principal_same_person", "secretary_same_person", "finance_same_person",
]);
// A חט"ב contact's fields are shown on the card only while its role is not "the same person".
const CHATIVA_FLAG = { principal_chativa: "principal_same_person", secretary_chativa: "secretary_same_person", finance_contact_chativa: "finance_same_person" };
const ROLE_LABELS = {
  principal: "מנהל/ת", principal_chativa: 'מנהל/ת חט"ב', secretary: "מנהלנ/ית", secretary_chativa: 'מנהלנ/ית חט"ב',
  finance_contact: "אחראי/ת כספים", finance_contact_chativa: 'אחראי/ת כספים חט"ב',
};
const LOCKED_STAFF_ONLY = "רק בעלים או מנהל יכולים לעדכן את זה בבית ספר קיים";
const LOCKED_REQUEST = "בקשת עדכון כוללת רק את פרטי הכרטיס — את זה יעדכן מנהל";

const norm = (v) => {
  if (isEmptyImportValue(v)) return "";
  if (Array.isArray(v)) return [...v].map(x => String(x).trim()).sort().join("|");
  if (typeof v === "number") return String(v);
  if (typeof v === "boolean") return v ? "1" : "0";
  if (typeof v === "object") return JSON.stringify(v);
  const s = String(v).trim();
  return /^-?\d+(\.\d+)?$/.test(s) ? String(Number(s)) : s;
};

function durationText(min) {
  const m = Number(min);
  if (!Number.isFinite(m) || m <= 0) return "";
  const h = Math.floor(m / 60);
  const r = m % 60;
  return h ? `${h}:${String(r).padStart(2, "0")} שעות` : `${r} דקות`;
}

function valueText(key, value, other) {
  if (isEmptyImportValue(value)) return "";
  if (key === "stage") return optionLabel(SCHOOL_STAGE_OPTIONS, value);
  if (key === "service_type") return optionLabel(SERVICE_TYPE_OPTIONS, value);
  if (key === "client_status") return optionLabel(CLIENT_STATUS_OPTIONS, value);
  if (key === "finance_software") {
    const label = optionLabel(FINANCE_SOFTWARE_OPTIONS, value);
    return value === "other" && other ? `${label} — ${other}` : label;
  }
  if (key === "order_method") {
    const list = Array.isArray(value) ? value : [value];
    return list.map(v => (v === "other" && other ? `אחר — ${other}` : optionLabel(FUNDING_METHOD_OPTIONS, v))).join(", ");
  }
  if (key === "order_amount_gefen") return `${Number(value).toLocaleString("he-IL")} ₪`;
  if (key.startsWith("meeting_duration_")) return durationText(value);
  if (key === "study_days") {
    const list = Array.isArray(value) ? value : [value];
    return list.map(d => STUDY_DAY_OPTIONS.find(o => o.value === d)?.label || d).join(", ");
  }
  if (Array.isArray(value)) return value.join(", ");
  const text = String(value);
  return other && (text === "אחר" || text === "other") ? `${text} — ${other}` : text;
}

const userName = (users, id) => {
  const u = (users || []).find(x => x.id === id);
  return u ? (u.full_name || u.email || "משתמש") : "משתמש";
};

// "גישה" the file gives an existing school: its accompanying advisors = the card's + the file's.
function fileAccess(final, current) {
  if (!final.access) return undefined;
  const advisors = [
    ...Object.values(current?.advisors || {}).flat(),
    ...Object.values(final.advisorIdsByType || {}).flat(),
  ];
  return accessRestriction(final.access, advisors);
}
const accessText = (value, users) => (value == null ? "כולם" : value.map(id => userName(users, id)).join(", "));

// final = { school, yearAdmin, advisorIdsByType, access, generalNotes } (what the row would save);
// current = preview's { school, year, advisors } of the card; editMode = direct | request.
// Returns [{ key, label, currentText, fileText, locked, defaultOn }] — only items the file changes.
export function compareItems(final, current, { isStaff, editMode, users }) {
  const items = [];
  const cur = current || { school: {}, year: {}, advisors: {} };
  const fileSchool = final.school || {};
  const lockYear = !isStaff ? LOCKED_STAFF_ONLY : (editMode === "request" ? LOCKED_REQUEST : null);
  const push = (item) => items.push({ ...item, defaultOn: !item.locked && !item.currentText });

  const keys = [
    ...IMPORT_FIELD_CONFIG.map(f => f.key).filter(k => k in fileSchool),
    ...Object.keys(fileSchool).filter(k => !LABELS[k]),
  ];
  for (const key of [...new Set(keys)]) {
    if (SKIP_SCHOOL_KEYS.has(key) || key.endsWith("_other_text") || YEAR_KEYS.includes(key) || key.startsWith("advisor_")) continue;
    const fileVal = fileSchool[key];
    if (isEmptyImportValue(fileVal)) continue;
    const otherKey = `${key}_other_text`;
    const fileOther = fileSchool[otherKey];
    const curVal = cur.school?.[key];
    const curOther = cur.school?.[otherKey];
    if (norm(fileVal) === norm(curVal) && norm(fileOther) === norm(curOther)) continue;
    const label = LABELS[key] || key;
    if (key === "stage") {
      push({ key, label, currentText: valueText(key, curVal), fileText: valueText(key, fileVal),
        locked: "משתנה רק בכרטיס בית הספר (חשבונות במערכת גפן)" });
      continue;
    }
    push({ key, label, currentText: valueText(key, curVal, curOther), fileText: valueText(key, fileVal, fileOther) });
  }

  const fileCoords = fileSchool.meeting_coordinators || {};
  const curCoords = cur.school?.meeting_coordinators || {};
  const changedSlots = Object.entries(fileCoords).filter(([slot, role]) => role && role !== curCoords[slot]);
  if (changedSlots.length) {
    const text = (coords, slots) => slots.map(s => `${SLOT_LABELS[s] || s}: ${ROLE_LABELS[coords[s]] || "—"}`).join(" · ");
    const slots = changedSlots.map(([s]) => s);
    push({ key: "meeting_coordinators", label: "מתאמי פגישות",
      currentText: slots.some(s => curCoords[s]) ? text(curCoords, slots) : "", fileText: text(fileCoords, slots) });
  }

  for (const key of YEAR_KEYS) {
    const fileVal = final.yearAdmin?.[key];
    const fileOther = final.yearAdmin?.[`${key}_other_text`];
    const curOther = cur.year?.[`${key}_other_text`];
    if (isEmptyImportValue(fileVal) || (norm(fileVal) === norm(cur.year?.[key]) && (isEmptyImportValue(fileOther) || norm(fileOther) === norm(curOther)))) continue;
    // An advisor may change the price on the card itself (any advisor with access), so a direct
    // update may too — only an update request can't carry it (decided 2026-12-27).
    const locked = key === "order_amount_gefen" ? (editMode === "request" ? LOCKED_REQUEST : null) : lockYear;
    push({ key, label: LABELS[key] || key, currentText: valueText(key, cur.year?.[key], curOther),
      fileText: valueText(key, fileVal, fileOther), locked });
  }

  for (const { key: t, label: typeLabel } of SERVICE_TYPE_TABS) {
    const have = cur.advisors?.[t] || [];
    const added = (final.advisorIdsByType?.[t] || []).filter(id => !have.includes(id));
    if (!added.length) continue;
    push({ key: `advisors_${t}`, label: `יועץ מלווה [${typeLabel}] — הוספה`,
      currentText: have.map(id => userName(users, id)).join(", "),
      fileText: `+ ${added.map(id => userName(users, id)).join(", ")}`, locked: lockYear });
  }

  // "גישה" — never ticked by default (the card's "כולם" is a value too): the importer decides
  // whether an existing school keeps its access or takes the file's (decided 2026-12-28).
  const access = fileAccess(final, cur);
  if (access !== undefined && norm(access ?? []) !== norm(cur.school?.restrict_access_to ?? [])) {
    items.push({ key: "restrict_access_to", label: "גישה", currentText: accessText(cur.school?.restrict_access_to, users),
      fileText: accessText(access, users), locked: null, defaultOn: false });
  }

  // Not ticked by default: re-importing the same file would add the same note again every time.
  if (String(final.generalNotes || "").trim()) {
    items.push({ key: "general_note", label: "הערה כללית (תתווסף לאזור ההערות)", currentText: "",
      fileText: String(final.generalNotes).trim(), locked: null, defaultOn: false });
  }
  return items;
}

// What to write for the ticked items: { school: card columns, year: "פרטי ליווי", advisors: ids to
// add per type, note: bool }.
export function existingSchoolPatch(final, pickedKeys) {
  const picked = new Set(pickedKeys);
  const fileSchool = final.school || {};
  const cur = final.current || { school: {} };
  const school = {};
  const year = {};
  const advisors = {};
  for (const key of picked) {
    if (key === "general_note" || key === "stage") continue;
    if (key === "restrict_access_to") { school.restrict_access_to = fileAccess(final, cur); continue; }
    if (key === "meeting_coordinators") {
      const merged = { ...(cur.school?.meeting_coordinators || {}) };
      for (const [slot, role] of Object.entries(fileSchool.meeting_coordinators || {})) if (role) merged[slot] = role;
      school.meeting_coordinators = merged;
      school.meeting_coordinator = Object.values(merged).find(Boolean) || null;
      continue;
    }
    if (YEAR_KEYS.includes(key)) {
      year[key] = final.yearAdmin[key];
      const otherKey = `${key}_other_text`;
      if (!isEmptyImportValue(final.yearAdmin[otherKey])) year[otherKey] = final.yearAdmin[otherKey];
      continue;
    }
    if (key.startsWith("advisors_")) {
      const t = key.slice("advisors_".length);
      const have = cur.advisors?.[t] || [];
      advisors[t] = (final.advisorIdsByType?.[t] || []).filter(id => !have.includes(id));
      continue;
    }
    school[key] = fileSchool[key];
    if (`${key}_other_text` in fileSchool) school[`${key}_other_text`] = fileSchool[`${key}_other_text`];
    const role = Object.keys(CHATIVA_FLAG).find(r => key.startsWith(`${r}_`));
    if (role) school[CHATIVA_FLAG[role]] = false;
  }
  // The file's advisors join whoever already sees a restricted school — never taken away.
  const added = Object.values(advisors).flat();
  if (added.length && !picked.has("restrict_access_to") && Array.isArray(cur.school?.restrict_access_to)) {
    school.restrict_access_to = [...new Set([...cur.school.restrict_access_to, ...added])];
  }
  return { school, year, advisors, note: picked.has("general_note") };
}
