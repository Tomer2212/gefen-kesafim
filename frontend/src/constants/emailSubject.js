// "נושא המייל" of a meeting-note email — mirrors backend/note_emails.py (DEFAULT_SUBJECT_TEMPLATE,
// SUBJECT_TAGS, render_subject); keep in sync. A template is stored with English keys
// ("{meeting_type}") and shown to the user with Hebrew labels ("{סוג פגישה}").

export const DEFAULT_SUBJECT_TEMPLATE = "סיכום פגישת {meeting_type} {meeting_date} - {school_name} {school_symbol}";

export const SUBJECT_TAGS = [
  { key: "meeting_type", label: "סוג פגישה", sample: "גפן" },
  { key: "meeting_date", label: "תאריך הפגישה", sample: "22/12/2026" },
  { key: "school_name", label: "שם מוסד רשמי", sample: "אולפנת בני עקיבא" },
  { key: "school_symbol", label: "סמל מוסד", sample: "210690" },
  { key: "city", label: "עיר", sample: "ירושלים" },
  { key: "sender_name", label: "שם השולח", sample: "ישראל ישראלי" },
];

export const SAMPLE_SUBJECT_VALUES = Object.fromEntries(SUBJECT_TAGS.map(t => [t.key, t.sample]));

const SEP = "[-–—|,:]";

// Stored form → what the user edits.
export function templateToDisplay(template) {
  let out = template || DEFAULT_SUBJECT_TEMPLATE;
  for (const t of SUBJECT_TAGS) out = out.split(`{${t.key}}`).join(`{${t.label}}`);
  return out;
}

// What the user typed → stored form (a Hebrew label in braces becomes its key).
export function displayToTemplate(text) {
  let out = (text || "").replace(/\s+/g, " ").trim();
  for (const t of SUBJECT_TAGS) out = out.split(`{${t.label}}`).join(`{${t.key}}`);
  return out;
}

export function renderSubject(template, values) {
  const keys = SUBJECT_TAGS.map(t => t.key).join("|");
  let out = ((template || "").trim() || DEFAULT_SUBJECT_TEMPLATE)
    .replace(new RegExp(`\\{(${keys})\\}`, "g"), (_, k) => String(values?.[k] ?? "").trim());
  out = out.replace(/\s+/g, " ");
  out = out.replace(new RegExp(`(?:\\s*${SEP}\\s*){2,}`, "g"), m => ` ${m.trim()[0]} `);
  out = out.replace(new RegExp(`^\\s*${SEP}\\s*|\\s*${SEP}\\s*$`, "g"), "").trim();
  return out.slice(0, 250);
}
