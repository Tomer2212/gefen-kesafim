// יועץ מלווה "טרם הוגדר" — mirrors backend/advisor_pending.py (keep in sync).
// schools.advisor_pending_types = advisor types (gefen/current/district) deliberately saved with no
// accompanying advisor. A type is pending only while marked AND its advisor list is empty.

export const ADVISOR_TYPES = ["gefen", "current", "district"];
export const PENDING_LABEL = "טרם הוגדר";

// Card meeting part → the advisor list it is booked on (takuma uses the גפן list).
const PART_ADVISOR_TYPE = { gefen: "gefen", current: "current", district: "district", takuma: "gefen" };

function advisorIds(list) {
  return (list || []).map(a => (typeof a === "string" ? a : a?.id)).filter(Boolean);
}

// lists: {gefen: [...], current: [...], district: [...]} — ids or profile objects.
export function pendingTypes(marked, lists) {
  return ADVISOR_TYPES.filter(t => (marked || []).includes(t) && advisorIds(lists?.[t]).length === 0);
}

// A school object from GET /schools/ (advisors_gefen/... lists of profiles).
export function schoolAdvisorLists(school) {
  return Object.fromEntries(ADVISOR_TYPES.map(t => [t, school?.[`advisors_${t}`] || []]));
}

export function schoolPendingTypes(school) {
  return pendingTypes(school?.advisor_pending_types, schoolAdvisorLists(school));
}

// Meeting types (gefen/current/district/takuma/gefen_current) that can't get a booking link because
// their accompanying advisor is "טרם הוגדר".
export function blockedMeetingTypes(school, meetingTypes) {
  const pending = new Set(schoolPendingTypes(school));
  if (!pending.size) return [];
  return [...new Set((meetingTypes || []).filter(p => {
    const sub = p === "gefen_current" ? ["gefen", "current"] : [p];
    return sub.some(s => pending.has(PART_ADVISOR_TYPE[s]));
  }))];
}

export const ADVISOR_PENDING_LINK_MESSAGE =
  "היועץ המלווה של בית הספר טרם הוגדר — לא ניתן לשלוח קישור לקביעת פגישה עד שיוגדר יועץ מלווה בכרטיס בית הספר.";

// A typed advisor column's names, or ["טרם הוגדר"] while that type is marked and empty — the
// dashboard / admin column value and its filter value.
export function advisorColumnNames(school, type) {
  const names = (school?.[`advisors_${type}`] || []).map(p => p.full_name || p.email);
  if (names.length) return names;
  return (school?.advisor_pending_types || []).includes(type) ? [PENDING_LABEL] : [];
}
