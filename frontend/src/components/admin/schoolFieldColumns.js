// School-card fields as table columns — shared by ניהול → בתי ספר (AdminPage) and ניהול → גבייה
// (AdminCollectionTab), so a field reads the same in both. Values are what a cell shows (labels,
// not raw codes) and what the Excel-style header filter (components/table/columnFilters) lists.
import { principalNames, gefenFilesResponsibleLines, meetingCoordinatorLines } from "../schoolContactLines";
import { schoolAccountsLabel } from "../../constants/gefenAccounts";
import { ministryStageLabel } from "../../constants/ministryStages";
import { PROFILE_SELECT_FIELDS, PROFILE_SELECT_KEYS, profileFieldLabel } from "../../constants/schoolProfileFields";
import { advisorColumnNames } from "../../constants/advisorPending";

export const SERVICE_TYPE_OPTIONS = [
  { value: "gefen", label: "גפן" },
  { value: "current", label: "שוטף" },
  { value: "gefen_current", label: "גפן+שוטף" },
  { value: "district", label: "מחוז" },
  { value: "takuma", label: "תקומה" },
];

// "אמצעי הזמנה" — multi-select from a closed list (school_year_admin_data.order_method, text[]).
export const FUNDING_METHOD_OPTIONS = [
  { value: "private", label: "פרטי" },
  { value: "authority", label: "רשות" },
  { value: "district", label: "מחוז" },
  { value: "other", label: "אחר" },
];

export const CLIENT_STATUS_OPTIONS = [
  { value: "active", label: "פעיל" },
  { value: "inactive", label: "לא פעיל" },
  { value: "in_progress", label: "בתהליך" },
  { value: "former", label: "לקוח עבר" },
];

export const FINANCE_SOFTWARE_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "kesafim2000", label: "כספים 2000" },
  { value: "payscool", label: "פייסקול" },
  { value: "schoolcash", label: "סקולקאש" },
  { value: "other", label: "אחר" },
];

export function optionLabel(options, value) {
  if (value === null || value === undefined || value === "") return null;
  return options.find(o => o.value === value)?.label || value;
}

// "אחר" carries an optional free-text name (schools.finance_software_other_text) → "אחר (פירוט)".
export function financeSoftwareDisplay(school) {
  const label = FINANCE_SOFTWARE_OPTIONS.find(o => o.value && o.value === school.finance_software)?.label || school.finance_software || "";
  const other = school.finance_software === "other" ? (school.finance_software_other_text || "").trim() : "";
  return other ? `${label} (${other})` : label;
}

// "חשבונות במערכת גפן" of the table's selected year (resolved_gefen_accounts, from the year
// data); falls back to the school list's current-year value until that loads.
export function accountsLabel(school, yad) {
  return schoolAccountsLabel(Array.isArray(yad?.resolved_gefen_accounts) ? { year_gefen_accounts: yad.resolved_gefen_accounts } : school);
}

// Display text of a contact column — shared by sorting/text filtering.
export function contactText(school, key) {
  if (key === "principal_name") return principalNames(school).join(", ");
  if (key === "meeting_coordinator_slots") return meetingCoordinatorLines(school).map(l => l.text).join("; ");
  if (key === "gefen_files_responsible_slots") return gefenFilesResponsibleLines(school).map(l => l.text).join("; ");
  return school[key] || "";
}

// "אנשי קשר" columns — same keys/labels as DashboardPage's CONTACT_COLUMNS, read-only in tables.
export const CONTACT_FIELD_COLUMNS = [
  { key: "principal_name",        label: "מנהל/ת" },
  { key: "secretary_name",        label: "מנהלנ/ית" },
  { key: "finance_contact_name",  label: "אחראי/ת כספים" },
  { key: "principal_email",       label: "מייל מנהל/ת" },
  { key: "secretary_email",       label: "מייל מנהלנ/ית" },
  { key: "finance_contact_email", label: "מייל אחראי/ת כספים" },
  { key: "principal_phone",       label: "טלפון מנהל/ת" },
  { key: "secretary_phone",       label: "טלפון מנהלנ/ית" },
  { key: "finance_contact_phone", label: "טלפון אחראי/ת כספים" },
  { key: "meeting_coordinator_slots",     label: "מתאם פגישות" },
  { key: "gefen_files_responsible_slots", label: 'אחראי/ת קבצי גפן' },
];

// The collection table's "עמודות לתצוגה" groups of card fields (read-only there).
export const SCHOOL_DETAIL_FIELD_COLUMNS = [
  { key: "symbol",              label: "סמל מוסד" },
  { key: "city",                label: "עיר" },
  { key: "authority",           label: "בעלות" },
  { key: "district",            label: "מחוז" },
  { key: "ministry_stage",      label: "שלב חינוך" },
  { key: "stage",               label: "חשבונות במערכת גפן" },
  { key: "education_authority", label: "רשות חינוך" },
  { key: "sector",              label: "מגזר" },
  ...PROFILE_SELECT_FIELDS.map(f => ({ key: f.key, label: f.label })),
  { key: "founded_year",        label: "שנת ייסוד" },
  { key: "finance_software",    label: "תוכנת כספים" },
];
export const SCHOOL_SUPPORT_FIELD_COLUMNS = [
  { key: "client_status",    label: "סטטוס לקוח" },
  { key: "service_type",     label: "סוג שירות" },
  { key: "order_method",     label: "אמצעי הזמנה" },
  { key: "advisor_gefen",    label: "יועץ מלווה [גפן]" },
  { key: "advisor_current",  label: "יועץ מלווה [שוטף]" },
  { key: "advisor_district", label: "יועץ מלווה [מחוז]" },
];
export const SCHOOL_FIELD_FMT = {
  founded_year: "int",
  order_method: "textMulti", advisor_gefen: "textMulti", advisor_current: "textMulti", advisor_district: "textMulti",
};

// "אמצעי הזמנה" with the "אחר" free text — "אחר — דרך הרשות", so a filter can pick one "אחר".
export function orderMethodValues(yad) {
  const other = (yad?.order_method_other_text || "").trim();
  return (yad?.order_method || []).map(v => (v === "other" && other ? `אחר — ${other}` : optionLabel(FUNDING_METHOD_OPTIONS, v)));
}

// Values of every card-field column above for one school (null = empty cell).
export function schoolCardFieldValues(school, yad) {
  const out = {
    symbol: school.symbol || null,
    city: school.city || null,
    authority: school.authority || null,
    district: school.district || null,
    ministry_stage: ministryStageLabel(school) || null,
    stage: accountsLabel(school, yad) || null,
    education_authority: school.education_authority || null,
    sector: school.sector || null,
    ...Object.fromEntries(PROFILE_SELECT_KEYS.map(k => [k, profileFieldLabel(school, k) || null])),
    founded_year: school.founded_year ?? null,
    finance_software: financeSoftwareDisplay(school) || null,
    client_status: optionLabel(CLIENT_STATUS_OPTIONS, yad?.client_status),
    service_type: optionLabel(SERVICE_TYPE_OPTIONS, yad?.service_type),
    order_method: orderMethodValues(yad),
    advisor_gefen: advisorColumnNames(school, "gefen"),
    advisor_current: advisorColumnNames(school, "current"),
    advisor_district: advisorColumnNames(school, "district"),
  };
  for (const c of CONTACT_FIELD_COLUMNS) out[c.key] = contactText(school, c.key) || null;
  return out;
}
