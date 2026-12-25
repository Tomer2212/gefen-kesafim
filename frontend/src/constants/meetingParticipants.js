// "משתתפים קבועים" — who from the school attends each type of meeting, set in the school card's work
// plan. Mirrors backend/meeting_participants.py — keep the two in sync. Stored inside the year's
// meeting_plan as participants = {gefen: ["principal", {extra: 2, name: "דנה לוי"}], current: [...], district: [...]}.
// A year whose plan has no "participants" key inherits the latest earlier year's (the server returns
// it as meeting_participants_effective / _from_year); {} = that year's own answer: none.
import { buildSchoolContacts } from "../components/meetings/schoolContacts";
import { coordinatorRefToParticipantKey, slotsForSchool } from "../components/meetings/meetingCoordinatorSlots";

export const PARTICIPANTS_KEY = "participants";
export const PARTICIPANT_TYPES = ["gefen", "current", "district"];
// Same keys and labels as the booking-link question (ConditionGroupsEditor PARTICIPANT_ROLE_OPTIONS).
export const FIXED_ROLE_OPTIONS = [
  { value: "principal", label: "מנהל/ת", nameField: "principal_name" },
  { value: "secretary", label: "מנהלנ/ית", nameField: "secretary_name" },
  { value: "finance_contact", label: "אחראי/ת כספים", nameField: "finance_contact_name" },
  { value: "meeting_coordinator", label: "מתאם/ת פגישות" },
];
const ROLE_VALUES = FIXED_ROLE_OPTIONS.map(o => o.value);
// A fixed role → its buildSchoolContacts keys [main, חט"ב].
const ROLE_KEYS = {
  principal: ["principal", "principal_chativa"],
  secretary: ["secretary", "secretary_chativa"],
  finance_contact: ["finance", "finance_contact_chativa"],
};
const TYPES_FOR_SERVICE = { gefen: ["gefen"], current: ["current"], district: ["district"], takuma: ["gefen"], gefen_current: ["gefen", "current"] };

const cleanName = s => String(s || "").split(/\s+/).filter(Boolean).join(" ");
const itemKey = item => (typeof item === "string" ? item : `extra:${cleanName(item?.name)}`);

function cleanList(items) {
  const out = [];
  const seen = new Set();
  for (const item of Array.isArray(items) ? items : []) {
    if (typeof item === "string") {
      if (!ROLE_VALUES.includes(item) || seen.has(item)) continue;
      seen.add(item);
      out.push(item);
    } else if (item && typeof item === "object") {
      const name = cleanName(item.name);
      const idx = Number.parseInt(item.extra, 10);
      if (!name || !(idx >= 0) || seen.has(`extra:${name}`)) continue;
      seen.add(`extra:${name}`);
      out.push({ extra: idx, name });
    }
  }
  return out;
}

// Same as meeting_participants.normalize: null stays null (inherit), an object is the year's own answer.
export function normalizeParticipants(value) {
  if (value == null || typeof value !== "object") return null;
  const out = {};
  for (const t of PARTICIPANT_TYPES) {
    const items = cleanList(value[t]);
    if (items.length) out[t] = items;
  }
  return out;
}

// The card's participants for a meeting of serviceType (גפן+שוטף = both), or null when none is set.
export function rolesFor(participants, serviceType) {
  const out = [];
  const seen = new Set();
  for (const t of TYPES_FOR_SERVICE[serviceType] || []) {
    for (const item of participants?.[t] || []) {
      const k = itemKey(item);
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(item);
    }
  }
  return out.length ? out : null;
}

// Index of the extra contact an entry points to: its index when the name still matches, else the
// single contact of that name; null when it left the card (never another person).
export function resolveExtra(school, entry) {
  const extras = school?.extra_contacts || [];
  const name = cleanName(entry?.name);
  const idx = entry?.extra;
  if (Number.isInteger(idx) && idx >= 0 && idx < extras.length && cleanName(extras[idx]?.name) === name) return idx;
  const matches = extras.map((c, i) => (name && cleanName(c?.name) === name ? i : -1)).filter(i => i >= 0);
  return matches.length === 1 ? matches[0] : null;
}

export function itemLabel(item, typeLabel = "") {
  if (typeof item !== "string") return item?.name || "";
  if (item === "meeting_coordinator") return typeLabel ? `מתאם/ת פגישות ${typeLabel}` : "מתאם/ת פגישות";
  return FIXED_ROLE_OPTIONS.find(o => o.value === item)?.label || item;
}

export function participantsSummary(participants, type) {
  return (participants?.[type] || []).map(i => itemLabel(i)).join(", ");
}

// The card participants of a meeting as buildSchoolContacts contacts (keys principal /
// principal_chativa / secretary / finance / extra_<i>) — pre-marking a new staff meeting or a
// direct-coordination range. stageScope = the meeting's division on a six-year school (tichon /
// chativa; empty = both). coordinatorKey: direct coordination's pseudo key for "the coordinator of
// this range" — without it the coordinator(s) are resolved to their contacts here.
// Returns null when the card sets nothing for the type (the caller keeps its own default).
export function cardMeetingContacts(school, participants, serviceType, stageScope = null, { coordinatorKey = null } = {}) {
  const items = rolesFor(participants, serviceType);
  if (!items || !school) return null;
  const contacts = buildSchoolContacts(school);
  const byKey = Object.fromEntries(contacts.map(c => [c.key, c]));
  const six = school.stage === "sheshshnati";
  const keys = [];
  const add = k => { if (k && byKey[k] && !keys.includes(k)) keys.push(k); };
  let coordinator = false;
  for (const item of items) {
    if (typeof item !== "string") {
      const idx = resolveExtra(school, item);
      if (idx != null) add(`extra_${idx}`);
    } else if (ROLE_KEYS[item]) {
      // A six-year school's role splits by division exactly like a booking link's
      // (tasks_router._role_slots_for_school): its חט"ב row for a חט"ב meeting, both for a joint one.
      const [main, chativa] = ROLE_KEYS[item];
      if (!six || stageScope !== "chativa") add(main);
      if (six && stageScope !== "tichon") add(byKey[chativa] ? chativa : main);
    } else if (item === "meeting_coordinator") {
      if (coordinatorKey) { coordinator = true; continue; }
      const slots = slotsForSchool(school, serviceType).filter(s =>
        !six || !stageScope || (stageScope === "tichon" ? !s.endsWith("_beinayim") : !s.endsWith("_tichon")));
      for (const slot of slots) add(coordinatorRefToParticipantKey(school.meeting_coordinators?.[slot]));
    }
  }
  const out = keys.map(k => byKey[k]);
  if (coordinator) out.push({ key: coordinatorKey });
  return out.length ? out : null;
}
