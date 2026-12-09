// "סבבי פגישות" — shared labels (backend/meeting_rounds.py STATUSES, in funnel order).
import { useEffect, useState } from "react";
import { MEETING_SERVICE_TYPE_LABELS } from "../tasks/taskShared";

// Below 1024px the setup screen's side-by-side panels become tabs. One layout at a time: the
// panels hold form fields, so they can't be in the page twice.
export function useNarrow() {
  const [narrow, setNarrow] = useState(() => window.matchMedia("(max-width: 1023px)").matches);
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 1023px)");
    const onChange = () => setNarrow(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return narrow;
}

export const ROUND_STATUS_META = {
  done: { label: "התקיימה", chip: "bg-emerald-100 text-emerald-800", bar: "bg-emerald-600" },
  booked: { label: "נקבעה", chip: "bg-emerald-50 text-emerald-700", bar: "bg-emerald-400" },
  partial: { label: "נקבעה חלקית", chip: "bg-lime-50 text-lime-800", bar: "bg-lime-400" },
  opened: { label: "פתח/ה את הלינק ולא קבע/ה", chip: "bg-amber-50 text-amber-800", bar: "bg-amber-400" },
  requested: { label: "קיבל/ה בקשה, טרם פתח/ה", chip: "bg-sky-50 text-sky-800", bar: "bg-sky-400" },
  problem: { label: "בעיה", chip: "bg-red-50 text-red-700", bar: "bg-red-400" },
  // The card's accompanying advisor is "טרם הוגדר" — no link can go out until it is set.
  advisor_pending: { label: "יועץ מלווה טרם הוגדר", chip: "bg-orange-50 text-orange-800", bar: "bg-orange-300" },
  untouched: { label: "טרם טופל", chip: "bg-slate-100 text-slate-700", bar: "bg-slate-300" },
  // Every meeting of the school belongs to advisors who book it themselves ("יועצים שקובעים לעצמם").
  self_scheduled: { label: "היועץ קובע בעצמו", chip: "bg-violet-50 text-violet-700", bar: "bg-violet-300" },
  // A round "לפי תוכנית": the school's plan asks nothing in this round (or it is ahead of its plan).
  not_needed: { label: "לא נדרשת בסבב", chip: "bg-slate-50 text-slate-500", bar: "bg-slate-200" },
  excluded: { label: "הוחרג מהסבב", chip: "bg-slate-50 text-slate-400", bar: "bg-slate-200" },
};
export const ROUND_STATUS_ORDER = ["done", "booked", "partial", "opened", "requested", "problem", "advisor_pending", "untouched", "self_scheduled", "not_needed"];

export const ROUND_PROBLEM_LABELS = {
  missing_service_type: "לא הוגדר סוג שירות בכרטיס",
  send_failed: "השליחה נכשלה",
  missing_contact: "חסר איש קשר",
  coordinator_conflict: "מתאם שונה לגפן ולשוטף — בשליחת תזכורת תופיע בחירה למי לשלוח",
  incomplete_meeting_config: "חסר יועץ או משך פגישה בכרטיס",
  advisor_pending: "יועץ מלווה טרם הוגדר",
  opted_out: "הוסר/ה מרשימת התפוצה",
  missing_plan: "חסרה תוכנית עבודה — יש למלא כמה פגישות",
  capacity_short: "ליועץ חסר זמן — לא נשלח",
};

// Month names by "MM" (a round's months).
export const MONTH_NAMES = {
  "09": "ספטמבר", "10": "אוקטובר", "11": "נובמבר", "12": "דצמבר", "01": "ינואר", "02": "פברואר",
  "03": "מרץ", "04": "אפריל", "05": "מאי", "06": "יוני", "07": "יולי", "08": "אוגוסט",
};

// A round "לפי תוכנית" — the parts a school's need is made of (backend/meeting_plan.py PART_LABELS).
export const PLAN_PART_LABELS = { gefen: "גפן", current: "שוטף", district: "מחוז", takuma: "תקומה", gefen_current: "גפן+שוטף" };

// "סמל 123456 · עירייה" — under a school's name wherever a round window names it.
export function schoolTitle(school) {
  return [school.symbol && `סמל ${school.symbol}`, school.authority].filter(Boolean).join(" · ");
}

// "Opened/received but did nothing" for this many days → suggested reminder.
export const STALE_REQUEST_DAYS = 7;

// The dashboard's "which meetings" breakdown — one group per kind of meeting a school is asked
// for. gefen_current splits by whether its גפן and שוטף advisors are the same people.
export const MEETING_KIND_ORDER = ["gefen", "current", "gefen_current_same", "gefen_current_diff", "gefen_current_separate", "district", "takuma", "missing", "self_scheduled", "not_needed"];

// From what the school is actually asked (required_types: after "לפי סוג שירות" and after the
// parts its self-scheduling advisors book are removed).
export function meetingKindOf(school) {
  if (school.status === "self_scheduled") return "self_scheduled";
  // "התאמת פגישות": none of its meetings is needed in this round (not a missing card type).
  if (school.status === "not_needed" && !(school.required_types || []).length) return "not_needed";
  const types = school.required_types || [];
  // The work plan books its גפן and שוטף meetings separately (whoever its advisors are).
  if (school.gefen_current_separate && school.card_service_type === "gefen_current"
      && types.length === 2 && types.includes("gefen") && types.includes("current")) return "gefen_current_separate";
  if (types.length === 2 && types.includes("gefen") && types.includes("current")) return "gefen_current_diff";
  const type = types[0];
  if (!type || !MEETING_SERVICE_TYPE_LABELS[type]) return "missing";
  if (type === "gefen_current") return school.gefen_current_same ? "gefen_current_same" : "gefen_current_diff";
  return type;
}

export function meetingKindLabel(kind, requirement) {
  switch (kind) {
    case "gefen": return "פגישת גפן";
    case "current": return "פגישת שוטף";
    case "gefen_current_same": return "פגישת גפן+שוטף (אותו יועץ)";
    case "gefen_current_diff":
      return requirement?.meeting_service_type === "by_service" && requirement?.gefen_current_split === "separate"
        ? "גפן+שוטף עם יועצים שונים — פגישות נפרדות"
        : "גפן+שוטף עם יועצים שונים — פגישה אחת עם שניהם";
    case "gefen_current_separate": return "גפן+שוטף — פגישות נפרדות (לפי תוכנית העבודה)";
    case "district": return "פגישת מחוז";
    case "takuma": return "פגישת תקומה";
    case "self_scheduled": return "היועץ קובע בעצמו (לא נשלחת בקשה)";
    case "not_needed": return "לא נדרשת פגישה בסבב (התאמת פגישות)";
    default: return "בלי סוג שירות בכרטיס";
  }
}

export function requirementLabel(req, planMode = null) {
  if (!req) return "";
  const type = req.meeting_service_type === "by_service"
    ? `לפי סוג השירות בכרטיס${req.gefen_current_split === "separate" ? " (גפן+שוטף עם יועצים שונים: נפרדות)" : req.gefen_current_split === "combined" ? " (גפן+שוטף עם יועצים שונים: פגישה אחת)" : ""}`
    : `פגישת ${MEETING_SERVICE_TYPE_LABELS[req.meeting_service_type] || req.meeting_service_type}`;
  const count = planMode === "plan" ? " · כמות לפי תוכנית העבודה של כל בית ספר"
    : (req.count_per_school || 1) > 1 ? ` · ${req.count_per_school} פגישות לכל בית ספר` : "";
  return `${type}${count}`;
}

export function daysSince(iso) {
  if (!iso) return null;
  return Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
}

// A round by the work plan that marks each meeting as in person / remote (🏫 per month,
// school_plan[sid][part].physical): one task sends each meeting where the round says, so there is
// no separate physical task and no "physical / remote mismatch" (meeting_rounds.marked_physical).
export function marksPerMeeting(round) {
  return round?.plan_mode === "plan" && Object.values(round.school_plan || {})
    .some(parts => Object.values(parts || {}).some(e => Array.isArray(e?.physical)));
}
