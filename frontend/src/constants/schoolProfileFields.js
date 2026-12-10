// Descriptive "פרטי מוסד" fields: סוג חינוך, מעמד משפטי, שפת לימודים, שנת ייסוד.
// Like ministryStages.js: the stored value IS the Hebrew string, and "אחר" carries free text in
// the matching `<key>_other_text` column. Descriptive only — never drives logic.
// Mirrors backend/school_profile_fields.py — keep in sync.

export const PROFILE_OTHER = "אחר";

export const PROFILE_SELECT_FIELDS = [
  { key: "education_type",    label: "סוג חינוך",    values: ["רגיל", "מיוחד", PROFILE_OTHER] },
  { key: "legal_status",      label: "מעמד משפטי",   values: ["רשמי", "פטור", "מוכר שאינו רשמי", "תרבותי-ייחודי", PROFILE_OTHER] },
  { key: "teaching_language", label: "שפת לימודים",  values: ["עברית", "ערבית", "אנגלית", "יידיש", PROFILE_OTHER] },
];

export const PROFILE_SELECT_KEYS = PROFILE_SELECT_FIELDS.map(f => f.key);

export const FOUNDED_YEAR_LABEL = "שנת ייסוד";
export const FOUNDED_YEAR_ERROR = "שנת ייסוד צריכה להיות 4 ספרות, למשל 1985";

// Every schools column these fields use — for forms, exports and the activity log.
export const PROFILE_FIELD_KEYS = [
  ...PROFILE_SELECT_KEYS.flatMap(k => [k, `${k}_other_text`]),
  "founded_year",
];

export const profileOptions = key => PROFILE_SELECT_FIELDS.find(f => f.key === key).values.map(v => ({ value: v, label: v }));

// "אחר (פירוט)" for "אחר" with free text, otherwise the stored value itself ("" when unset).
export function profileFieldLabel(school, key) {
  const value = school?.[key] || "";
  const other = value === PROFILE_OTHER ? (school?.[`${key}_other_text`] || "").trim() : "";
  return other ? `${value} (${other})` : value;
}

// Empty is allowed; otherwise exactly 4 digits starting with 1 or 2.
export function isValidFoundedYear(value) {
  const text = String(value ?? "").trim();
  return !text || /^[12]\d{3}$/.test(text);
}

// The form's text -> what the API gets (null when empty).
export const foundedYearForApi = value => (String(value ?? "").trim() ? Number(String(value).trim()) : null);

// Free typing in a year box: digits only, at most 4.
export const foundedYearInput = text => String(text ?? "").replace(/\D/g, "").slice(0, 4);

const normalize = text => String(text ?? "").replace(/[\s\-_.,'"׳״()/\\]+/g, "");

// Excel import: -> { [key]: value, [key_other_text]: text }. Never fails — text that names no
// listed value is kept as "אחר" + the original text, so nothing the file said is lost.
export function matchProfileSelect(key, raw) {
  const text = String(raw ?? "").trim();
  const otherKey = `${key}_other_text`;
  if (!text) return { [key]: null, [otherKey]: null };
  const field = PROFILE_SELECT_FIELDS.find(f => f.key === key);
  const hit = field.values.find(v => normalize(v) === normalize(text));
  if (hit) return { [key]: hit, [otherKey]: null };
  return { [key]: PROFILE_OTHER, [otherKey]: text };
}
