export const MEETING_STATUS_OPTIONS = [
  { value: "scheduled",  label: "נקבעה",   color: "#c2410c", bg: "#fff7ed", dot: "#f97316" },
  { value: "completed",  label: "בוצעה",   color: "#15803d", bg: "#f0fdf4", dot: "#22c55e" },
  { value: "cancelled",  label: "בוטלה",   color: "#b91c1c", bg: "#fef2f2", dot: "#ef4444" },
  // Same as "cancelled" everywhere (calendar, reminders, tasks); only tells managers the
  // cancellation's cause was looked into. See meeting_labels.is_cancelled_like.
  { value: "cancelled_reviewed", label: "בוטלה ונבדקה", color: "#9f1239", bg: "#fff1f2", dot: "#fb7185" },
  { value: "postponed",  label: "נדחתה",   color: "#1d4ed8", bg: "#eff6ff", dot: "#3b82f6" },
  { value: "other",      label: "אחר",     color: "#475569", bg: "#f8fafc", dot: "#94a3b8" },
];
export const STATUS_MAP = Object.fromEntries(MEETING_STATUS_OPTIONS.map(s => [s.value, s]));

// Past-mode meeting imports intentionally copy the org's own status wording verbatim from their
// Excel file (documentation only, no automations triggered) rather than forcing it onto one of
// the 5 canonical values above — see ImportMeetingsModal.jsx's buildRowsFromSheet. That means
// meeting.status can legitimately be free text that isn't a STATUS_MAP key. Anywhere that shows
// a status badge/label should go through this helper instead of `STATUS_MAP[value] || STATUS_MAP.other`,
// so an unrecognized-but-real value is shown as-is rather than being mislabeled "אחר".
export function getStatusDisplay(rawStatus) {
  if (!rawStatus) return STATUS_MAP.other;
  return STATUS_MAP[rawStatus] || { value: rawStatus, label: rawStatus, color: "#475569", bg: "#f8fafc", dot: "#94a3b8" };
}

export const MEETING_TYPE_OPTIONS = [
  { value: "physical", label: "פיזי" },
  { value: "remote",   label: "מרחוק" },
];

// Same value set as school-level service_type (school_year_admin_data.service_type) — kept
// identical so a school's default can be copied onto a new meeting without mapping.
export const MEETING_SERVICE_TYPE_OPTIONS = [
  { value: "gefen",         label: "גפן" },
  { value: "current",       label: "שוטף" },
  { value: "gefen_current", label: "גפן+שוטף" },
  { value: "district",      label: "מחוז" },
  { value: "takuma",        label: "תקומה" },
];

// Default for a new meeting's "סוג" field: copy the school's own service_type as-is. All four
// values now map cleanly to a default advisor (see resolveDefaultAdvisorIds below), so there's
// no more ambiguous case to leave blank.
export function defaultMeetingServiceType(schoolServiceType) {
  return schoolServiceType || null;
}

// Given a meeting's service type and the school's three per-service-type advisor lists
// (arrays of profile objects, as returned by GET /schools/{id}/advisors/{service_type}),
// returns the deduplicated union of advisor IDs that should default into "יועץ מבצע".
// gefen_current merges both the gefen and current lists (same advisor in both counted once).
export function resolveDefaultAdvisorIds(serviceType, { gefenAdvisors = [], currentAdvisors = [], districtAdvisors = [] }) {
  let list;
  if (serviceType === "gefen") list = gefenAdvisors;
  else if (serviceType === "current") list = currentAdvisors;
  else if (serviceType === "district") list = districtAdvisors;
  else if (serviceType === "gefen_current") list = [...gefenAdvisors, ...currentAdvisors];
  else if (serviceType === "takuma") list = gefenAdvisors;
  else list = [];
  return [...new Set(list.map(a => a.id))];
}

// For an advisor-role user creating a new meeting: default "סוג" to whichever service type(s)
// *they personally* are the designated "יועץ מלווה" for at this school, not the school's full
// (possibly combined) configured type — e.g. a school configured as "גפן+שוטף" whose שוטף
// advisor adds a meeting should default to "שוטף" alone, not the combined type they don't
// fully cover. Falls back to the school's configured type if the advisor isn't personally
// listed in any of the three per-service-type lists.
export function personalDefaultServiceType(schoolServiceType, userId, { gefenAdvisors = [], currentAdvisors = [], districtAdvisors = [] }) {
  const isGefen = gefenAdvisors.some(a => a.id === userId);
  const isCurrent = currentAdvisors.some(a => a.id === userId);
  const isDistrict = districtAdvisors.some(a => a.id === userId);
  if (isGefen && isCurrent) return "gefen_current";
  if (isGefen) return "gefen";
  if (isCurrent) return "current";
  if (isDistrict) return "district";
  return schoolServiceType || null;
}

export const STATUS_SORT_ORDER = { completed: 0, scheduled: 1, postponed: 2, other: 3 };

// Ordered service-type buckets for the "פגישות שבוצעו" breakdown — the detail rows above the
// meetings-table summary footer, and the matching optional columns on DashboardPage / AdminPage.
// "none" = meeting_service_type is empty/null (a meeting whose "סוג" was never set).
export const MEETING_SERVICE_TYPE_BREAKDOWN = [
  { key: "gefen",         label: "גפן" },
  { key: "current",       label: "שוטף" },
  { key: "gefen_current", label: "גפן+שוטף" },
  { key: "district",      label: "מחוז" },
  { key: "takuma",        label: "תקומה" },
  { key: "none",          label: "ללא סוג" },
];

// Column-picker ordering for the per-service-type "פגישות/שעות שבוצעו" breakdown columns on
// DashboardPage / AdminPage. Same buckets as MEETING_SERVICE_TYPE_BREAKDOWN, but מחוז comes
// before גפן+שוטף (product request). MEETING_SERVICE_TYPE_BREAKDOWN itself is left untouched
// since it drives the meetings-table summary footer order.
export const MEETING_SERVICE_TYPE_BREAKDOWN_COL_ORDER = [
  { key: "gefen",         label: "גפן" },
  { key: "current",       label: "שוטף" },
  { key: "district",      label: "מחוז" },
  { key: "gefen_current", label: "גפן+שוטף" },
  { key: "takuma",        label: "תקומה" },
  { key: "none",          label: "ללא סוג" },
];

// minutes → "H:MM שעות" / "H שעות" / "M דק'" (same wording as the summary footer's total).
export function formatMeetingMinutes(totalMinutes) {
  if (!totalMinutes || totalMinutes <= 0) return "—";
  const h = Math.floor(totalMinutes / 60);
  const m = totalMinutes % 60;
  if (h === 0) return `${m} דק'`;
  if (m === 0) return `${h} שעות`;
  return `${h}:${String(m).padStart(2, "0")} שעות`;
}

export const HEBREW_MONTHS = ["ינואר","פברואר","מרץ","אפריל","מאי","יוני","יולי","אוגוסט","ספטמבר","אוקטובר","נובמבר","דצמבר"];

// "בפועל" columns of a meeting row (MeetingRow, and the calls table's linked-meeting tooltip).
export function formatActualDuration(seconds) {
  if (!seconds) return "0:00";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function sumOfflineSeconds(entries) {
  let total = 0;
  for (const e of (entries || [])) {
    if (!e.start_time || !e.end_time) continue;
    const [sh, sm] = e.start_time.split(":").map(Number);
    const [eh, em] = e.end_time.split(":").map(Number);
    const diff = (eh * 60 + em) - (sh * 60 + sm);
    if (diff > 0) total += diff * 60;
  }
  return total;
}

export function formatMeetingDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit", year: "numeric" });
}
