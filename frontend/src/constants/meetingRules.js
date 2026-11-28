// אילו פגישות המערכת סופרת מול תוכנית העבודה. Mirrors backend/meeting_rules.py (keep in sync):
// {count_by, min_minutes, min_by_part, length_by, long_meeting, past_status, show_past}.
// Round > school > org. Nothing is answered by default — isRuleComplete must hold before saving.
// The texts are written for someone who sees this screen for the first time.
export const EMPTY_RULE = { count_by: null, min_minutes: 20, min_by_part: {}, length_by: null, long_meeting: null, past_status: {}, show_past: null };
export const RULE_PARTS = [["gefen", "גפן"], ["current", "שוטף"], ["district", "מחוז"], ["takuma", "תקומה"]];
export const MAX_RULE_MINUTES = 600;

export const PAST_STATUSES = [
  { value: "scheduled", label: "נקבעה", hint: "אף אחד לא עדכן אם היא התקיימה" },
  { value: "postponed", label: "נדחתה" },
  { value: "cancelled", label: "בוטלה" },
  { value: "cancelled_reviewed", label: "בוטלה ונבדקה" },
  { value: "other", label: "אחר" },
];
export const PAST_ACTIONS = [["count", "לספור"], ["skip", "לא לספור"], ["ask", "להציג לי ואחליט"]];
export const STATUS_LABELS = { completed: "בוצעה", ...Object.fromEntries(PAST_STATUSES.map(s => [s.value, s.label])) };

// The first question still unanswered (1-4), or null when the rule can be saved.
export function firstMissing(rule) {
  if (!rule?.count_by || (rule.count_by === "min" && !(rule.min_minutes > 0)) || (rule.count_by === "time" && !rule.long_meeting)) return 1;
  if (rule.count_by !== "all" && !rule.length_by) return 2;
  if (!PAST_STATUSES.every(s => rule.past_status?.[s.value])) return 3;
  if (typeof rule.show_past !== "boolean") return 4;
  return null;
}
export const isRuleComplete = rule => firstMissing(rule) === null;

// What is sent to the server: answers of questions that aren't asked any more are left out.
export function cleanRule(rule) {
  if (!rule) return null;
  return {
    count_by: rule.count_by,
    min_minutes: rule.count_by === "min" ? rule.min_minutes : 0,
    min_by_part: rule.count_by === "min" ? rule.min_by_part || {} : {},
    length_by: rule.count_by === "all" ? "actual" : rule.length_by,
    long_meeting: rule.count_by === "time" ? rule.long_meeting : "cap",
    past_status: rule.past_status, show_past: rule.show_past,
  };
}

const lengthText = rule => (rule.length_by === "planned" ? "לפי הזמן שנרשם" : "לפי הזמן שהושקע בפועל");

// One short line ("רק פגישה של לפחות 20 דקות, לפי הזמן שהושקע בפועל").
export function ruleSummary(rule) {
  if (!rule?.count_by) return "עוד לא נקבע";
  if (rule.count_by === "all") return "כל פגישה שרשומה במערכת";
  if (rule.count_by === "time") return `לפי סך כל הזמן, ${lengthText(rule)}`;
  const parts = RULE_PARTS.filter(([k]) => rule.min_by_part?.[k] != null).map(([k, l]) => `${l}: ${rule.min_by_part[k]}`);
  return `רק פגישה של לפחות ${rule.min_minutes} דקות${parts.length ? ` (${parts.join(", ")})` : ""}, ${lengthText(rule)}`;
}

// The whole choice in a few sentences ("מה בחרתם").
export function ruleSentences(rule) {
  const by = action => PAST_STATUSES.filter(s => rule.past_status?.[s.value] === action).map(s => s.label).join(", ");
  const out = [`המערכת תספור: ${ruleSummary(rule)}.`];
  if (by("count")) out.push(`פגישה שהתאריך שלה עבר ורשום לידה ${by("count")} — תיספר.`);
  if (by("skip")) out.push(`פגישה שהתאריך שלה עבר ורשום לידה ${by("skip")} — לא תיספר.`);
  if (by("ask")) out.push(`פגישה שהתאריך שלה עבר ורשום לידה ${by("ask")} — נציג לכם לפני יצירת הסבב, ותחליטו.`);
  out.push(rule.show_past
    ? "אם עד הסבב התקיימו פחות או יותר פגישות מהמתוכנן — נציג לכם, ותחליטו."
    : "אם עד הסבב התקיימו פחות או יותר פגישות מהמתוכנן — לא נתייחס לזה.");
  return out;
}
