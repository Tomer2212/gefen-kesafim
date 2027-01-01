// The school Excel import's field list, mapping-window layout and value matchers ("ייבוא מאקסל"),
// shared by ניהול → בתי ספר and the home screen's "+ הוסף בית ספר" (useSchoolImport).
// Also the few school-field option lists they need, which AdminPage uses too.
import { MINISTRY_STAGE_OPTIONS, MINISTRY_STAGE_OTHER } from "../../constants/ministryStages";
import { DISTRICT_OPTIONS } from "../../constants/clientEntities";
import { CLIENT_STATUS_OPTIONS, FINANCE_SOFTWARE_OPTIONS, FUNDING_METHOD_OPTIONS, SERVICE_TYPE_OPTIONS } from "../admin/schoolFieldColumns";
import { PROFILE_OTHER, PROFILE_SELECT_KEYS, profileOptions } from "../../constants/schoolProfileFields";
import { GRADE_ORDER } from "../../constants/gradeLevels";

// schools.stage, shown as "חשבונות במערכת גפן" — see SchoolPage.jsx's SCHOOL_STAGE_OPTIONS.
export const ADMIN_SCHOOL_STAGE_LABEL = {
  yesodi:      "חשבון אחד – יסודי",
  beinayim:    'חשבון אחד – חט"ב',
  tikkon:      "חשבון אחד – עליונה",
  sheshshnati: 'שני חשבונות – חט"ב + עליונה',
  other:       "אחר",
};

// The 3 per-service-type "יועץ מלווה [גפן/שוטף/מחוז]" lists (school_advisors_gefen/current/
// district) — same set used on SchoolPage's ליווי sub-sections.
export const SERVICE_TYPE_TABS = [
  { key: "gefen", label: "גפן" },
  { key: "current", label: "שוטף" },
  { key: "district", label: "מחוז" },
];

export const SECTOR_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "יהודי", label: "יהודי" },
  { value: "ערבי", label: "ערבי" },
  { value: "צ'רקסי", label: "צ'רקסי" },
  { value: "בדואי", label: "בדואי" },
  { value: "דרוזי", label: "דרוזי" },
];

// Which of the 3 typed advisor lists are mandatory, given the school's own "סוג שירות" value —
// gefen_current requires both גפן and שוטף advisors to be set. Mirrors SchoolPage.jsx/AddSchoolPage.jsx.
export function activeServiceTypes(serviceType) {
  if (serviceType === "gefen") return ["gefen"];
  if (serviceType === "current") return ["current"];
  if (serviceType === "district") return ["district"];
  if (serviceType === "gefen_current") return ["gefen", "current"];
  if (serviceType === "takuma") return ["gefen"];
  return [];
}

export const SCHOOL_STAGE_OPTIONS = [
  { value: "",            label: "בחר חשבונות במערכת גפן",                 divisionType: null },
  { value: "yesodi",      label: ADMIN_SCHOOL_STAGE_LABEL.yesodi,      divisionType: "yesodi" },
  { value: "beinayim",    label: ADMIN_SCHOOL_STAGE_LABEL.beinayim,    divisionType: "beinayim" },
  { value: "tikkon",      label: ADMIN_SCHOOL_STAGE_LABEL.tikkon,      divisionType: "tikkon" },
  { value: "sheshshnati", label: ADMIN_SCHOOL_STAGE_LABEL.sheshshnati, divisionType: null },
  { value: "other",       label: ADMIN_SCHOOL_STAGE_LABEL.other,       divisionType: null },
];

// Normalize a digits-only phone value coming from the schools Excel import so it always
// carries a leading Israeli 0. Excel files often store the number without the leading 0
// (e.g. "544201796", "25334461") or with an international country code (e.g. "+972-54-...",
// "00972...", "972..."). Applied ONLY on the import path — manual entry has its own validation.
//   00972XXXXXXXXX / 972XXXXXXXXX  -> 0XXXXXXXXX   (country code -> leading 0)
//   5XXXXXXXX / 2XXXXXXX ...       -> 05XXXXXXXX / 02XXXXXXX  (missing leading 0 -> add it)
//   0XXXXXXXXX                     -> unchanged (already valid)
export function normalizeImportedPhone(digits) {
  let s = String(digits || "").replace(/\D/g, "");
  if (!s) return "";
  if (s.startsWith("00972")) return "0" + s.slice(5);
  if (s.startsWith("972")) return "0" + s.slice(3);
  if (!s.startsWith("0")) return "0" + s;
  return s;
}

export const WEEKDAY_OPTIONS = [
  { value: "sun", label: "א" },
  { value: "mon", label: "ב" },
  { value: "tue", label: "ג" },
  { value: "wed", label: "ד" },
  { value: "thu", label: "ה" },
  { value: "fri", label: "ו" },
];

export const STUDY_DAY_OPTIONS = [
  ...WEEKDAY_OPTIONS,
  { value: "sat", label: "ש" },
];

export const SUPERVISION_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "ממלכתי", label: "ממלכתי" },
  { value: "ממלכתי דתי", label: "ממלכתי דתי" },
  { value: "חרדי", label: "חרדי" },
];

export const IMPORT_FIELDS_BASE = [
  { key: "name",                  label: "שם בית ספר",          required: true, requiredUnlessFill: true },
  { key: "symbol",                label: "סמל מוסד",             required: true },
  { key: "city",                  label: "עיר",                  required: false },
  { key: "authority",             label: "בעלות",                required: false },
  { key: "ministry_stage",        label: "שלב חינוך",            required: false, hint: 'כפי שמוגדר במשרד החינוך — יסודי בלבד / חט"ב בלבד / עליונה בלבד / יסודי וחט"ב / חט"ב + עליונה / יסודי ועליונה / יסודי חט"ב ועליונה. ערך אחר יישמר כ"אחר" עם הטקסט המקורי' },
  { key: "stage",                 label: "חשבונות במערכת גפן",     required: false, hint: 'חשבון אחד יסודי / חשבון אחד חט"ב / חשבון אחד עליונה / שש שנתי (שני חשבונות חט"ב + עליונה) / אחר. אם העמודה ריקה ושלב החינוך הוא "יסודי בלבד" / "חט"ב בלבד" / "עליונה בלבד" — יושלם אוטומטית' },
  { key: "finance_software",      label: "תוכנת כספים",          required: false, hint: "כספים 2000 / פייסקול / סקולקאש / אחר" },
  { key: "address",               label: "כתובת",                required: false },
  { key: "district",              label: "מחוז",                 required: false, hint: "צפון / דרום / מרכז / ירושלים / העיר ירושלים / תל-אביב / חיפה / חינוך התיישבותי / חרדי" },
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
  { key: "order_method",          label: "אמצעי הזמנה",           required: false, hint: "פרטי / רשות / מחוז / אחר — כמה ערכים מפרידים בפסיק; פירוט ל\"אחר\" אחרי מקף (אחר - דרך העמותה)" },
  { key: "order_amount_gefen",    label: "מחיר כולל מע\"מ",       required: false, hint: "מספר בלבד" },
  { key: "client_status",         label: "סטטוס לקוח",            required: true, hint: "פעיל / לא פעיל / בתהליך / לקוח עבר" },
  { key: "access",                label: "גישה",                  required: false, hint: "כולם / היועצים המלווים / שמות או מיילים של משתמשים מופרדים בפסיק. ריק = כולם" },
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
export const IMPORT_LAYOUT = [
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
export const COORDINATOR_FIXED_ROLES = [
  { value: "principal", label: "מנהל/ת" },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "finance_contact", label: "אחראי/ת כספים" },
];
export const COORDINATOR_FIXED_ROLES_SPLIT = [
  ...COORDINATOR_FIXED_ROLES,
  { value: "principal_chativa", label: 'מנהל/ת חט"ב' },
  { value: "secretary_chativa", label: 'מנהלנ/ית חט"ב' },
  { value: "finance_contact_chativa", label: 'אחראי/ת כספים חט"ב' },
];
export const withoutOther = (opts) => opts.filter(o => o.value && o.value !== "other" && o.value !== PROFILE_OTHER && o.value !== MINISTRY_STAGE_OTHER).map(({ value, label }) => ({ value, label }));
export const CONTACT_PREFIX = { principal: "principal", secretary: "secretary", finance: "finance_contact" };
export const IMPORT_FIELD_EXTRAS = {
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
  order_method: { section: "service", fixed: { kind: "select", options: withoutOther(FUNDING_METHOD_OPTIONS) } },
  order_amount_gefen: { section: "service", fixed: { kind: "number" } },
  access: { section: "service", fixed: { kind: "access" } },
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
export const IMPORT_FROM_DIRECTORY = new Set(["name", "city", "address", "school_phone", "principal_name", "district", "authority", "ministry_stage",
  "education_authority", "supervision", "sector", "grade_levels", "study_days", ...PROFILE_SELECT_KEYS, "founded_year"]);
export const IMPORT_FIELD_CONFIG = IMPORT_FIELDS_BASE.map(f => {
  const extra = IMPORT_FIELD_EXTRAS[f.key] || {};
  const field = { ...f, ...extra, fromDirectory: IMPORT_FROM_DIRECTORY.has(f.key) };
  if (f.key.startsWith("coordinator_")) {
    Object.assign(field, { section: "coordinators", table: extra.split ? "coordinators_six" : "coordinators",
      fixed: { kind: "role", options: extra.split ? COORDINATOR_FIXED_ROLES_SPLIT : COORDINATOR_FIXED_ROLES } });
  }
  return field;
});

export const USER_IMPORT_FIELD_CONFIG = [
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
export function isBlankOrError(v) {
  const t = String(v ?? "").trim();
  if (!t) return true;
  if (/^[-–—]+$/.test(t)) return true;
  if (["n/a", "na", "null", "none", "nan", "#value"].includes(t.toLowerCase())) return true;
  if (/^#[a-z0-9_/]*[!?]?$/i.test(t)) return true; // #N/A #REF! #NAME? #DIV/0! #GETTING_DATA …
  return false;
}

// Ordered-rules matcher: first rule whose token list hits the normalized key wins.
export function matchClosed(raw, rules, emptyValue = "") {
  if (isBlankOrError(raw)) return { value: emptyValue, status: "ok" };
  const key = normFinanceKey(raw); // lowercase + strip spaces / punctuation / quotes
  if (!key) return { value: emptyValue, status: "ok" };
  for (const rule of rules) {
    if (rule.tokens.some(tok => key.includes(tok))) return { value: rule.value, status: "ok" };
  }
  return { value: emptyValue, status: "none" };
}

export const STAGE_RULES = [
  { value: "tikkon",      tokens: ["עליונה", "חטע", "חטיבהעליונה", "תיכון", "תיכונית", "tichon", "tikon", "highschool"] },
  { value: "beinayim",    tokens: ["חטיבתביניים", "חטב", "ביניים", "beinayim", "middleschool"] },
  { value: "yesodi",      tokens: ["יסודי", "יסודית", "יסוד", "yesodi", "elementary", "primary"] },
  { value: "sheshshnati", tokens: ["שששנתי", "ששסנתי", "6שנתי", "שישנתי", "sheshshnati", "sixyear"] },
  { value: "other",       tokens: ["אחר", "אחרת", "other", "misc"] },
];
export const matchStage = (raw) => matchClosed(raw, STAGE_RULES, "");

export const DISTRICT_RULES = [
  { value: "תל-אביב",        tokens: ["תלאביב", "תל", "telaviv"] },
  { value: "צפון",            tokens: ["צפון", "צפוני", "north"] },
  { value: "דרום",            tokens: ["דרום", "דרומי", "south"] },
  { value: "העיר ירושלים",    tokens: ["העירירושלים", "מנחי"] },
  { value: "ירושלים",         tokens: ["ירושלים", "ירושלם", "jerusalem"] },
  { value: "חיפה",            tokens: ["חיפה", "haifa"] },
  { value: "חינוך התיישבותי", tokens: ["התיישבותי", "חינוךהתיישבותי", "חנה", "התיישבות"] },
  { value: "חרדי",            tokens: ["חרדי", "חרדית", "מחוזחרדי"] },
  { value: "מרכז",            tokens: ["מרכז", "מרכזי", "center", "central"] },
];
export const matchDistrict = (raw) => matchClosed(raw, DISTRICT_RULES, "");

export const SECTOR_RULES = [
  { value: "יהודי",  tokens: ["יהוד", "jewish"] },
  { value: "ערבי",   tokens: ["ערב", "arab"] },
  { value: "צ'רקסי", tokens: ["צרקס", "circass"] },
  { value: "בדואי",  tokens: ["בדוא", "בדוו", "bedou"] },
  { value: "דרוזי",  tokens: ["דרוז", "druze", "druz"] },
];
export const matchSector = (raw) => matchClosed(raw, SECTOR_RULES, "");

export const SUPERVISION_RULES = [
  { value: "ממלכתי דתי", tokens: ["דתי", "ממד"] },
  { value: "ממלכתי",     tokens: ["ממלכתי", "ממלכתית", "state"] },
  { value: "חרדי",       tokens: ["חרדי", "חרדית", "עצמאי", "מעיין", "ביתיעקב", "חבד"] },
];
export const matchSupervision = (raw) => matchClosed(raw, SUPERVISION_RULES, "");

// Service type needs a combo case (גפן + שוטף → gefen_current), so it isn't a plain ordered list.
export const SVC_GEFEN = ["גפן", "gefen", "gefn"];
export const SVC_CURRENT = ["שוטף", "שטף", "current", "shotef", "ongoing"];
export const SVC_DISTRICT = ["מחוז", "מחוזי", "district", "machoz"];
export function matchServiceType(raw) {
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

export function matchClientStatus(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const key = normFinanceKey(raw);
  if (!key) return { value: null, status: "ok" };
  if ((key.includes("לא") && key.includes("פעיל")) || key.includes("inactive")) return { value: "inactive", status: "ok" };
  if (key.includes("פעיל") || key.includes("active")) return { value: "active", status: "ok" };
  if (key.includes("תהליך") || key.includes("הליך") || key.includes("בטיפול") || key.includes("inprogress") || key.includes("process")) return { value: "in_progress", status: "ok" };
  if (key.includes("עבר") || key.includes("לשעבר") || key.includes("ישן") || key.includes("former") || key.includes("past")) return { value: "former", status: "ok" };
  return { value: null, status: "none" };
}

export const COORD_RULES = [
  { value: "secretary",       tokens: ["מנהלנ", "מזכיר", "מזכ", "secretary"] },
  { value: "finance_contact", tokens: ["כספים", "גזבר", "חשב", "הנהח", "הנהלתחשבונות", "finance", "bookkeep", "treasurer", "accountant"] },
  { value: "principal",       tokens: ["מנהל", "מנכ", "principal", "director", "headmaster"] },
];
// Role-word only. Returns "principal" | "secretary" | "finance_contact" | null.
export const matchCoordinatorWord = (raw) => matchClosed(raw, COORD_RULES, null).value;

// Full coordinator resolution: role word first, then an exact identity match
// (name / email / phone) against THIS row's own imported contacts — including חט"ב variants,
// since a slot-specific column (e.g. "מתאם פגישות — שוטף חט\"ב") can only be resolved by word
// to the BASE role (a generic word like "מנהלנית" can't disambiguate base vs. חט"ב on its own),
// but CAN be resolved by identity (name/email/phone) to either, since those are unique per
// contact regardless of which slot column they were entered under.
// -> { role, via: "word" | "identity" } | null (unresolved → problems modal).
export function resolveCoordinator(raw, school) {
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
export const GRADE_BY_DIGIT = { "1": "א", "2": "ב", "3": "ג", "4": "ד", "5": "ה", "6": "ו", "7": "ז", "8": "ח", "9": "ט", "10": "י", "11": "יא", "12": "יב", "13": "יג", "14": "יד" };
export function normGradeToken(tok) {
  const s = String(tok || "").replace(/כית(ות|ה)?/g, "").replace(/["'׳״]/g, "").replace(/\s+/g, "").trim();
  if (!s) return null;
  if (/^\d+$/.test(s)) return GRADE_BY_DIGIT[s] || null;
  return GRADE_ORDER.includes(s) ? s : null;
}
export const DAY_ORDER = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
export const DAY_ALIASES = [
  { value: "sun", toks: ["א", "ראשון", "1", "sun"] },
  { value: "mon", toks: ["ב", "שני", "2", "mon"] },
  { value: "tue", toks: ["ג", "שלישי", "3", "tue"] },
  { value: "wed", toks: ["ד", "רביעי", "4", "wed"] },
  { value: "thu", toks: ["ה", "חמישי", "5", "thu"] },
  { value: "fri", toks: ["ו", "שישי", "6", "fri"] },
  { value: "sat", toks: ["ש", "שבת", "7", "sat"] },
];
export function normDayToken(tok) {
  const s = String(tok || "").replace(/^יום/, "").replace(/["'׳״]/g, "").replace(/\s+/g, "").trim().toLowerCase();
  if (!s) return null;
  for (const d of DAY_ALIASES) if (d.toks.includes(s)) return d.value;
  return null;
}
export function matchTokenList(raw, order, normTok) {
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
export const matchGradeLevels = (raw) => matchTokenList(raw, GRADE_ORDER, normGradeToken);
export const matchStudyDays = (raw) => matchTokenList(raw, DAY_ORDER, normDayToken);

// "אמצעי הזמנה" (school_year_admin_data.order_method, several values): only the card's exact
// words are recognized — anything else is asked once per value in the problems window (decided
// 2026-12-27). "אחר - דרך העמותה" / "אחר: ..." = "אחר" + its free text.
export function matchOrderMethod(raw) {
  if (isBlankOrError(raw)) return { value: [], status: "ok", unknown: [], otherText: "" };
  const byLabel = Object.fromEntries(FUNDING_METHOD_OPTIONS.map(o => [normFinanceKey(o.label), o.value]));
  const out = [];
  const unknown = [];
  let otherText = "";
  for (const part of String(raw).split(/[,;/+]/).map(t => t.trim()).filter(Boolean)) {
    const other = part.match(/^אחר\s*[-–—:(]\s*(.*?)\)?$/);
    if (other) {
      out.push("other");
      if (other[1].trim()) otherText = otherText ? `${otherText}, ${other[1].trim()}` : other[1].trim();
      continue;
    }
    const v = byLabel[normFinanceKey(part)];
    if (v) out.push(v); else unknown.push(part);
  }
  const value = FUNDING_METHOD_OPTIONS.map(o => o.value).filter(v => out.includes(v));
  return { value, status: unknown.length ? "none" : "ok", unknown: [...new Set(unknown)], otherText };
}

// "מחיר כולל מע\"מ": "12,500" · "₪12,500" · "12500 ש\"ח". Not a number → asked in the problems window.
export function matchOrderAmount(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const s = String(raw).replace(/[^\d.]/g, "");
  const n = parseFloat(s);
  return s && Number.isFinite(n) ? { value: n, status: "ok" } : { value: null, status: "none" };
}

// --- numeric columns: meeting allocation (count) & duration (minutes) -------
export function matchMeetingAllocation(raw) {
  if (isBlankOrError(raw)) return { value: null, status: "ok" };
  const s = String(raw).replace(/[^\d.,]/g, "").replace(/,/g, ".");
  const n = parseFloat(s);
  return Number.isFinite(n) ? { value: n, status: "ok" } : { value: null, status: "none" };
}
// Flexible: "90" · "1:30" · "1.5" / "1.5 שעות" · "45 דק'" · "2 שעות" · "שעה וחצי" · "חצי שעה" · "שעתיים"
export function matchMeetingDuration(raw) {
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
export const FINANCE_SOFTWARE_ALIASES = {
  kesafim2000: ["כספים2000", "כספים", "כספי2000", "כספיים2000", "כספיםאלפיים", "תוכנתכספים", "kesafim2000", "kesafim", "ksafim2000", "ksafim", "caspim2000", "2000"],
  payscool: ["פייסקול", "פיסקול", "פייסקל", "פייסכול", "פייסקולתשלומים", "payscool", "payscol", "payschool", "payskool", "payscul", "pyscool", "paycool"],
  schoolcash: ["סקולקאש", "סקולקש", "סקולכאש", "סקולק", "סקולקאשאונליין", "schoolcash", "scoolcash", "schoolcach", "skoolcash", "schoolkash", "schoolcashonline"],
};

export function normFinanceKey(raw) {
  return String(raw || "").toLowerCase().replace(/[\s\-_.,'"׳״()/\\]+/g, "");
}

// -> { value, status }. status: "ok" (matched, or empty) | "none" (present but not confidently recognized).
export function matchFinanceSoftware(raw) {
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
export function normalizeFinanceSoftware(raw) {
  return matchFinanceSoftware(raw).value;
}

export function normalizeRole(raw) {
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
export const isEmptyImportValue = (v) =>
  v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0)
  || (typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0);

export const normNameKey = (s) => String(s || "").replace(/ /g, " ").replace(/\s+/g, " ").trim().toLowerCase();
export const normEmailKey = (s) => String(s || "").replace(/\s+/g, "").trim().toLowerCase();
export function normPhoneKey(s) {
  let d = String(s || "").replace(/\D/g, "");
  if (/^972\d{9}$/.test(d)) d = "0" + d.slice(3);
  return d;
}
export const EMAIL_RE = /[^\s,;]+@[^\s,;]+\.[^\s,;]+/g;
export const PHONE_RE = /(?:\+?972[-\s]?|0)\d(?:[-\s]?\d){7,9}/g;

// Build lookup maps { key -> [userId, ...] } so name/email/phone collisions surface as "ambiguous".
export function buildUserMatchIndex(users) {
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
export function matchAdvisorToken(token, idx) {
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
export function smartSplitPart(part, idx) {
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
// "גישה" (schools.restrict_access_to) — one rule for the file's cell, the fixed value and the
// comparison with an existing card (decided 2026-12-28):
//   null (nothing given) → a new school is open to everyone; an existing card keeps its access
//   { all: true } → everyone (null) · { withAdvisors, ids } → the school's accompanying advisors
//   (when withAdvisors) + those users; nobody left → everyone, like the card's selector.
export const ACCESS_ALL = "all";
export const ACCESS_ADVISORS = "advisors";
// Exact words only (decided 2026-12-28: no guessing) — anything else is asked in the problems
// window, which also offers "כולם" / "היועצים המלווים" (ACCESS_PICK_*) as answers.
const isAccessAll = (key) => key === "כולם";
const isAccessAdvisors = (key) => key === "היועציםהמלווים";
export const ACCESS_PICK_ALL = "__access_all__";
export const ACCESS_PICK_ADVISORS = "__access_advisors__";
// The row's access after the problems window: its picks may hold the two words above.
export function accessFromPicks(access, ids) {
  if (!access) return null;
  if (ids.includes(ACCESS_PICK_ALL)) return { all: true, ids: [] };
  return {
    ...access,
    withAdvisors: !!access.withAdvisors || ids.includes(ACCESS_PICK_ADVISORS),
    ids: ids.filter(id => id !== ACCESS_PICK_ADVISORS),
  };
}
export function resolveAccessCell(rawCell, idx) {
  const raw = String(rawCell || "").replace(/ /g, " ").trim();
  if (isBlankOrError(raw)) return { spec: null, ids: [], problems: [] };
  const parts = raw.split(/[,;\n]+/).map(t => t.trim()).filter(Boolean);
  let withAdvisors = false;
  const names = [];
  for (const part of parts) {
    const key = normFinanceKey(part);
    if (isAccessAll(key)) return { spec: { all: true }, ids: [], problems: [] };
    if (isAccessAdvisors(key)) withAdvisors = true;
    else names.push(part);
  }
  const users = names.length ? resolveAdvisorCell(names.join(","), idx) : { ids: [], problems: [] };
  return { spec: { all: false, withAdvisors }, ids: users.ids, problems: users.problems };
}
// The fixed value ("ערך קבוע") is stored as "all" | "advisors" | [user ids].
export function accessSpecFromFixed(v) {
  if (v === ACCESS_ALL) return { spec: { all: true }, ids: [] };
  if (v === ACCESS_ADVISORS) return { spec: { all: false, withAdvisors: true }, ids: [] };
  return { spec: { all: false, withAdvisors: false }, ids: [...(v || [])] };
}
// -> restrict_access_to (null = everyone). `advisorIds` = the school's accompanying advisors.
export function accessRestriction(access, advisorIds) {
  if (!access || access.all) return null;
  const ids = [...new Set([...(access.withAdvisors ? advisorIds : []), ...(access.ids || [])])];
  return ids.length ? ids : null;
}

export function resolveAdvisorCell(rawCell, idx) {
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
