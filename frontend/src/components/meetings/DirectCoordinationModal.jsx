import { useEffect, useState } from "react";
import { SEPARATE_KEY } from "../../constants/meetingPlan";
import { cardMeetingContacts } from "../../constants/meetingParticipants";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { buildSchoolContacts } from "./schoolContacts";
import { COORDINATOR_ROLE_FIELDS, coordinatorRefToParticipantKey, resolveMeetingCoordinatorForSlot, slotForMeetingServiceType } from "./meetingCoordinatorSlots";
import EfficientCalendarFields from "./EfficientCalendarFields";
import { DirectCoordinationResolutionModal } from "./DirectCoordinationResolutionModal";
import AdvisorAccessGrantModal from "./AdvisorAccessGrantModal";
import DirectStyleDateInput from "../tasks/DirectStyleDateInput";
import { formatDateDMY } from "../tasks/taskShared";
import { ACADEMIC_YEARS, DEFAULT_ACADEMIC_YEAR } from "../../constants/academicYears";
import { MEETING_TYPE_OPTIONS } from "./constants";
import { ADVISOR_PENDING_LINK_MESSAGE, blockedMeetingTypes } from "../../constants/advisorPending";

const SERVICE_TYPE_OPTIONS = [
  { value: "gefen", label: "גפן" },
  { value: "current", label: "שוטף" },
  { value: "district", label: "מחוז" },
  { value: "takuma", label: "תקומה" },
];

// "גפן+שוטף" — a single combined meeting with the school's גפן and שוטף advisors together (all of
// them must be free), offered when the school has both (see isGefenCurrentOffered below). When
// the two divisions have different coordination contacts, the manager picks who gets the link.
const GEFEN_CURRENT_OPTION = { value: "gefen_current", label: "גפן+שוטף" };
const ALL_SERVICE_TYPE_OPTIONS = [
  SERVICE_TYPE_OPTIONS[0], SERVICE_TYPE_OPTIONS[1], GEFEN_CURRENT_OPTION, SERVICE_TYPE_OPTIONS[2], SERVICE_TYPE_OPTIONS[3],
];

// Up to 5 hours — a combined "גפן+שוטף" meeting defaults to the sum of two lengths.
const DURATION_OPTIONS = Array.from({ length: (300 - 30) / 15 + 1 }, (_, i) => 30 + i * 15);
const MAX_DURATION = DURATION_OPTIONS[DURATION_OPTIONS.length - 1];
const COORDINATOR_TYPE_LABELS = { gefen: "גפן", current: "שוטף" };

// "לפי סוג שירות בכרטיס בית ספר" — fills a range from the card's service type for the year
// (the school is known here, so the range shows exactly what will be sent; tasks resolve the same
// rule per school on the backend, task_logic.expand_meeting_condition).
const CARD_DURATION_FIELDS = {
  gefen: ["meeting_duration_gefen"], takuma: ["meeting_duration_gefen"], current: ["meeting_duration_current"],
  district: ["meeting_duration_district"], gefen_current: ["meeting_duration_gefen", "meeting_duration_current"],
};
const SERVICE_TYPE_LABELS = { gefen: "גפן", current: "שוטף", gefen_current: "גפן+שוטף", district: "מחוז", takuma: "תקומה" };

function formatDuration(minutes) {
  if (minutes < 60) return `${minutes} דק'`;
  const hours = minutes / 60;
  return Number.isInteger(hours) ? `${hours} שעות` : `${Math.floor(hours)}:${String(minutes % 60).padStart(2, "0")} שעות`;
}

let rangeIdCounter = 0;
let segmentIdCounter = 0;
function newDateSegment() {
  segmentIdCounter += 1;
  return { localId: segmentIdCounter, start: "", end: "" };
}
const MAX_DATE_SEGMENTS = 10;

function segmentsOverlap(a, b) {
  return !!(a.start && a.end && b.start && b.end && a.start <= b.end && b.start <= a.end);
}

function newRange() {
  rangeIdCounter += 1;
  return {
    localId: rangeIdCounter,
    serviceType: "",
    stageScope: "",
    dateSegments: [newDateSegment()],
    duration: 60,
    participantKeys: [],
    advisorMode: "default",
    advisorId: "",
    advisorChoices: {}, // {part: [advisor ids]} — see advisorChoiceParts
    coordinatorType: "", // gefen_current only, when the גפן and שוטף coordinators differ
    meetingType: "remote",
    allowTimeRangeSearch: null, // required yes/no — no default, must be explicitly answered
    minFreeWindow: null, // "יומן יעיל" — required, no default (see EfficientCalendarFields)
    startGrid: null,
    requestedUploadYears: [DEFAULT_ACADEMIC_YEAR], // which academic year(s) the secretary will be asked for files
  };
}

// Same mapping as MeetingRow.jsx's typedAdvisorsForServiceType — "takuma" reuses the school's
// גפן advisor list (no typed advisor table of its own); gefen_current is both lists together.
function typedAdvisorIdsForServiceType(serviceType, school) {
  let list;
  if (serviceType === "gefen") list = school?.advisors_gefen;
  else if (serviceType === "current") list = school?.advisors_current;
  else if (serviceType === "district") list = school?.advisors_district;
  else if (serviceType === "takuma") list = school?.advisors_gefen;
  else if (serviceType === "gefen_current") list = [...(school?.advisors_gefen || []), ...(school?.advisors_current || [])];
  else list = [];
  return [...new Set((list || []).map(a => a.id))];
}

// "יותר מיועץ מלווה אחד מאותו סוג" — same rule as the backend's _advisor_choice_parts: the card
// lists a range draws on ("גפן+שוטף" = a גפן part + a שוטף part, or one part when both lists are the
// same people). A part with 2+ advisors needs the manager's pick: one of them, or all of them.
const ADVISOR_CHOICE_PART_LABELS = { gefen: "גפן", current: "שוטף", district: "מחוז", gefen_current: "גפן+שוטף" };
function advisorChoiceParts(serviceType, school) {
  const types = serviceType === "gefen_current" ? ["gefen", "current"] : serviceType === "takuma" ? ["gefen"] : [serviceType];
  const parts = types.filter(t => ADVISOR_CHOICE_PART_LABELS[t]).map(t => ({ part: t, ids: typedAdvisorIdsForServiceType(t, school) }));
  if (parts.length === 2 && parts[0].ids.length && parts[0].ids.length === parts[1].ids.length
      && parts[0].ids.every(id => parts[1].ids.includes(id))) {
    return [{ part: "gefen_current", ids: parts[0].ids }];
  }
  return parts;
}
function chosenPartIds(r, part, ids) {
  return (r.advisorChoices?.[part] || []).filter(id => ids.includes(id));
}
// Parts of a "default"-advisor range still waiting for the manager's pick.
function openAdvisorChoiceParts(r, school) {
  if (r.advisorMode === "manual" || !r.serviceType) return [];
  return advisorChoiceParts(r.serviceType, school).filter(({ part, ids }) => ids.length > 1 && !chosenPartIds(r, part, ids).length);
}

function resolveRangeAdvisorIds(r, school) {
  if (r.advisorMode === "manual") return r.advisorId ? [r.advisorId] : [];
  const out = [];
  for (const { part, ids } of advisorChoiceParts(r.serviceType, school)) {
    const chosen = ids.length > 1 ? chosenPartIds(r, part, ids) : [];
    for (const id of chosen.length ? chosen : ids) if (!out.includes(id)) out.push(id);
  }
  return out;
}

// "גפן+שוטף" is offered whenever the school has both a גפן and a שוטף advisor — the same or
// different people (one meeting with all of them, at a time they're all free).
function isGefenCurrentOffered(school) {
  return typedAdvisorIdsForServiceType("gefen", school).length > 0
    && typedAdvisorIdsForServiceType("current", school).length > 0;
}

// The גפן and שוטף coordination contacts for one combined-meeting range (by its division).
function gefenCurrentCoordinators(school, stageScope) {
  const gefenSlot = slotForMeetingServiceType(school, "gefen", stageScope);
  const currentSlot = slotForMeetingServiceType(school, "current", stageScope);
  return {
    gefenSlot, currentSlot,
    gefen: gefenSlot ? resolveMeetingCoordinatorForSlot(school, gefenSlot) : null,
    current: currentSlot ? resolveMeetingCoordinatorForSlot(school, currentSlot) : null,
  };
}

function coordinatorsDiffer(coords) {
  return !!(coords.gefen?.email && coords.current?.email
    && coords.gefen.email.trim().toLowerCase() !== coords.current.email.trim().toLowerCase());
}

// The coordination slot a range's link goes to — mirrors send_direct_coordination_request: a
// combined meeting uses the שוטף slot unless the manager picked גפן, or only גפן has a contact.
function rangeCoordinatorSlot(school, r) {
  if (r.serviceType !== "gefen_current") return slotForMeetingServiceType(school, r.serviceType, r.stageScope);
  const coords = gefenCurrentCoordinators(school, r.stageScope);
  if (!coords.currentSlot) return null;
  if (coordinatorsDiffer(coords)) return r.coordinatorType === "gefen" ? coords.gefenSlot : coords.currentSlot;
  if (coords.gefen?.email && !coords.current?.email) return coords.gefenSlot;
  return coords.currentSlot;
}

// "מתאם פגישות [סוג]" participant — a pseudo key in participantKeys, expanded on send.
const COORDINATOR_PARTICIPANT_KEY = "__coordinator__";

// The coordination slots a range's "מתאם פגישות" participant invites: its division's slot, and
// for a combined גפן+שוטף meeting both the גפן and the שוטף one (both coordinators are invited).
function coordinatorParticipantSlots(school, r) {
  if (!r.serviceType) return [];
  if (r.serviceType === "gefen_current") {
    const coords = gefenCurrentCoordinators(school, r.stageScope);
    return [coords.gefenSlot, coords.currentSlot].filter(Boolean);
  }
  const slot = slotForMeetingServiceType(school, r.serviceType, r.stageScope);
  return slot ? [slot] : [];
}

// Concrete participants for the "מתאם פגישות" pick, one per person (same key or email = once).
function coordinatorParticipants(school, r) {
  return dedupeParticipants(coordinatorParticipantSlots(school, r)
    .map(slot => resolveMeetingCoordinatorForSlot(school, slot))
    .filter(Boolean)
    .map(c => ({ key: coordinatorRefToParticipantKey(c.role), name: c.name, email: c.email || null, role_label: c.roleLabel })));
}

function dedupeParticipants(list) {
  const keys = new Set(), emails = new Set();
  return list.filter(p => {
    const email = (p.email || "").trim().toLowerCase();
    if (keys.has(p.key) || (email && emails.has(email))) return false;
    keys.add(p.key);
    if (email) emails.add(email);
    return true;
  });
}

// allowPermanentAccess=false: an advisor with "הרשאות ניהול" may grant temporary access only.
export function DirectCoordinationModal({ school: initialSchool, advisors, onClose, onSent, allowPermanentAccess = true }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [school, setSchool] = useState(initialSchool);
  const [ranges, setRanges] = useState([newRange()]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [sentInfo, setSentInfo] = useState(null); // { bookingUrl }
  const [showResolution, setShowResolution] = useState(false);
  const [advisorAccessModal, setAdvisorAccessModal] = useState(null); // {advisorId, advisorName, startDate, endDate}
  const [yearAdminData, setYearAdminData] = useState(null);

  const contacts = buildSchoolContacts(school);
  const gefenCurrentOffered = isGefenCurrentOffered(school);

  // Only needed to compute the "גפן+שוטף" default duration (sum of the school's own per-type
  // meeting durations) — school_year_admin_data isn't included on the school object the modal
  // receives from GET /schools/.
  useEffect(() => {
    let cancelled = false;
    axios.get(`/schools/${school.id}/year-admin-data`, { params: { academic_year: DEFAULT_ACADEMIC_YEAR } })
      .then(res => { if (!cancelled) setYearAdminData(res.data || null); })
      .catch(() => { if (!cancelled) setYearAdminData(null); });
    return () => { cancelled = true; };
  }, [school.id]);

  // The school card's גפן length + שוטף length, or null while either one is empty (the
  // manager then picks a length; a guessed default would book the wrong slot size). The card
  // takes any hours:minutes value, so the sum is rounded UP to the 15-minute steps that the
  // select and the server (_DIRECT_COORDINATION_DURATIONS) accept — e.g. 45 + 50 → 1:45.
  function gefenCurrentDefaultDuration() {
    const g = yearAdminData?.meeting_duration_gefen;
    const c = yearAdminData?.meeting_duration_current;
    if (!g || !c) return null;
    return Math.min(Math.max(Math.ceil((g + c) / 15) * 15, DURATION_OPTIONS[0]), MAX_DURATION);
  }
  function gefenCurrentMissingDurations() {
    return [
      !yearAdminData?.meeting_duration_gefen && "גפן",
      !yearAdminData?.meeting_duration_current && "שוטף",
    ].filter(Boolean);
  }

  // A type's length from the card, rounded up to the 15-minute steps (null while any part is empty).
  function cardDuration(serviceType) {
    const values = (CARD_DURATION_FIELDS[serviceType] || []).map(f => yearAdminData?.[f]);
    if (!values.length || values.some(v => !v)) return null;
    const total = values.reduce((a, b) => a + b, 0);
    return Math.min(Math.max(Math.ceil(total / 15) * 15, DURATION_OPTIONS[0]), MAX_DURATION);
  }
  function rangeForType(r, serviceType) {
    const duration = cardDuration(serviceType);
    return {
      ...r, serviceType, coordinatorType: "", advisorMode: "default", advisorId: "", byServiceChoice: "applied",
      cardDurationMissing: !duration,
      ...(serviceType === "current" ? { stageScope: "" } : {}),
      ...(duration ? { duration } : {}),
    };
  }
  // The card's גפן and שוטף advisors are the same people (one combined meeting, no question).
  function sameGefenCurrentAdvisors() {
    const g = typedAdvisorIdsForServiceType("gefen", school), c = typedAdvisorIdsForServiceType("current", school);
    return g.length > 0 && g.length === c.length && g.every(id => c.includes(id));
  }
  function applyCardServiceType(r) {
    const cardType = yearAdminData?.service_type;
    if (!SERVICE_TYPE_LABELS[cardType]) {
      updateRange(r.localId, { byServiceChoice: "missing" });
      return;
    }
    // The work plan says its גפן and שוטף meetings are booked separately — split, no question
    // (backend task_logic.expand_meeting_condition).
    if (cardType === "gefen_current" && yearAdminData?.meeting_plan?.[SEPARATE_KEY]) {
      resolveGefenCurrentSplit(r, "separate");
      return;
    }
    if (cardType === "gefen_current" && !sameGefenCurrentAdvisors()) {
      updateRange(r.localId, { byServiceChoice: "ask" });
      return;
    }
    setRanges(prev => prev.map(x => x.localId === r.localId ? rangeForType(x, cardType) : x));
  }
  // The answer for a גפן+שוטף school whose גפן and שוטף advisors differ.
  function resolveGefenCurrentSplit(r, split) {
    if (split === "combined") {
      setRanges(prev => prev.map(x => x.localId === r.localId ? rangeForType(x, "gefen_current") : x));
      return;
    }
    rangeIdCounter += 1;
    const currentRange = {
      ...rangeForType(r, "current"), localId: rangeIdCounter,
      dateSegments: r.dateSegments.map(seg => ({ ...newDateSegment(), start: seg.start, end: seg.end })),
    };
    setRanges(prev => prev.flatMap(x => x.localId === r.localId ? [rangeForType(x, "gefen"), currentRange] : [x]));
  }

  function allResolvedAdvisorIds() {
    const ids = new Set();
    for (const r of ranges) for (const id of resolveRangeAdvisorIds(r, school)) ids.add(id);
    return [...ids];
  }

  function updateRange(localId, patch) {
    setRanges(prev => prev.map(r => r.localId === localId ? { ...r, ...patch } : r));
  }

  function updateDateSegment(rangeLocalId, segmentLocalId, patch) {
    setRanges(prev => prev.map(r => r.localId !== rangeLocalId ? r : {
      ...r, dateSegments: r.dateSegments.map(s => s.localId === segmentLocalId ? { ...s, ...patch } : s),
    }));
  }

  function addDateSegment(rangeLocalId) {
    setRanges(prev => prev.map(r => r.localId !== rangeLocalId || r.dateSegments.length >= MAX_DATE_SEGMENTS ? r : {
      ...r, dateSegments: [...r.dateSegments, newDateSegment()],
    }));
  }

  function removeDateSegment(rangeLocalId, segmentLocalId) {
    setRanges(prev => prev.map(r => r.localId !== rangeLocalId || r.dateSegments.length <= 1 ? r : {
      ...r, dateSegments: r.dateSegments.filter(s => s.localId !== segmentLocalId),
    }));
  }

  function toggleParticipant(localId, key) {
    setRanges(prev => prev.map(r => {
      if (r.localId !== localId) return r;
      const has = r.participantKeys.includes(key);
      // A pick by hand ends the pre-marking from the card for this meeting.
      return { ...r, participantsTouched: true, participantsFromCard: false,
        participantKeys: has ? r.participantKeys.filter(k => k !== key) : [...r.participantKeys, key] };
    }));
  }

  // "משתתפים קבועים" of the card (its work plan, per meeting type) pre-mark a meeting's participants
  // until the manager picks by hand; they follow the type / division while untouched.
  const prefillKey = ranges.map(r => `${r.localId}|${r.serviceType}|${r.stageScope}|${r.participantsTouched ? 1 : 0}`).join(",");
  useEffect(() => {
    const people = yearAdminData?.meeting_participants_effective;
    if (!people) return;
    setRanges(prev => {
      let changed = false;
      const next = prev.map(r => {
        if (r.participantsTouched || !r.serviceType) return r;
        const picked = cardMeetingContacts(school, people, r.serviceType, r.stageScope || null, { coordinatorKey: COORDINATOR_PARTICIPANT_KEY });
        if (!picked) {
          if (!r.participantsFromCard) return r;
          changed = true;
          return { ...r, participantKeys: [], participantsFromCard: false };
        }
        const keys = picked.map(c => c.key);
        if (r.participantsFromCard && keys.length === r.participantKeys.length && keys.every(k => r.participantKeys.includes(k))) return r;
        changed = true;
        return { ...r, participantKeys: keys, participantsFromCard: true };
      });
      return changed ? next : prev;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yearAdminData, school, prefillKey]);

  function removeRange(localId) {
    setRanges(prev => prev.length > 1 ? prev.filter(r => r.localId !== localId) : prev);
  }

  function validate() {
    for (const r of ranges) {
      if (!r.serviceType) return "יש לבחור סוג פגישה (גפן/שוטף/מחוז/תקומה) לכל טווח";
      if (blockedMeetingTypes(school, [r.serviceType]).length) return ADVISOR_PENDING_LINK_MESSAGE;
      if (resolveRangeAdvisorIds(r, school).length === 0) return "יש לבחור יועץ מבצע לכל פגישה";
      const openChoice = openAdvisorChoiceParts(r, school)[0];
      if (openChoice) {
        return `לבית הספר מוגדרים כמה יועצים מלווים ל${ADVISOR_CHOICE_PART_LABELS[openChoice.part]} — יש לבחור עבור מי לקבוע את הפגישה`;
      }
      for (const seg of r.dateSegments) {
        if (!seg.start || !seg.end) return "יש למלא תאריך תקין לכל טווח תאריכים";
        if (seg.start > seg.end) return "תאריך ההתחלה מאוחר מתאריך הסיום באחד הטווחים";
      }
      if (r.participantKeys.length === 0) return "יש לבחור לפחות משתתף אחד לכל פגישה";
      if (r.allowTimeRangeSearch === null) return 'יש לענות על השאלה "האם לאפשר לבית הספר אפשרויות נוספות לשעת הפגישה?" (שדה חובה) לכל פגישה';
      if (r.minFreeWindow === null) return 'יש לבחור "שמירה על יומן יעיל" (שדה חובה) לכל פגישה';
      if (r.startGrid === null) return 'יש לבחור "שעת התחלה של הפגישה" (שדה חובה) לכל פגישה';
      if (slotForMeetingServiceType(school, r.serviceType, r.stageScope) === null) {
        return 'יש לבחור חטיבה (תיכון/חט"ב) לכל פגישה מסוג גפן/שוטף/תקומה בבית ספר שש-שנתי';
      }
      if (r.serviceType === "gefen_current" && !r.coordinatorType && coordinatorsDiffer(gefenCurrentCoordinators(school, r.stageScope))) {
        return "יש לבחור למי לשלוח את בקשת התיאום לפגישת גפן+שוטף (לגפן ולשוטף מוגדרים אחראי/ות תיאום שונים)";
      }
    }
    return "";
  }

  // The set of distinct coordination slots this request touches — used both to detect
  // problems (hasProblems) and to drive the per-slot resolution modal.
  function neededCoordinatorSlots() {
    const slots = new Set();
    for (const r of ranges) {
      const slot = rangeCoordinatorSlot(school, r);
      if (slot) slots.add(slot);
      // A coordinator invited as a participant must have an email too. A slot with no
      // coordinator at all is just skipped (nobody to invite), like on the backend. An extra
      // contact can't be completed in the resolution modal (saving there would replace the
      // coordinator with a fixed role), so its missing email is only shown on the pill.
      if (r.participantKeys.includes(COORDINATOR_PARTICIPANT_KEY)) {
        for (const s of coordinatorParticipantSlots(school, r)) {
          const c = resolveMeetingCoordinatorForSlot(school, s);
          if (c && !c.email && COORDINATOR_ROLE_FIELDS[c.role]) slots.add(s);
        }
      }
    }
    return [...slots];
  }

  function participantRoleKeysNeeded() {
    const keys = new Set();
    for (const r of ranges) for (const k of r.participantKeys) if (k !== COORDINATOR_PARTICIPANT_KEY) keys.add(k);
    return [...keys];
  }

  function hasProblems() {
    const slotsUnresolved = neededCoordinatorSlots().some(slot => {
      const c = resolveMeetingCoordinatorForSlot(school, slot);
      return !c || !c.email;
    });
    if (slotsUnresolved) return true;
    const contactsByKey = Object.fromEntries(contacts.map(c => [c.key, c]));
    return participantRoleKeysNeeded().some(k => !contactsByKey[k]?.email);
  }

  function schedulingWindow() {
    const starts = ranges.flatMap(r => r.dateSegments.map(s => s.start)).filter(Boolean);
    const ends = ranges.flatMap(r => r.dateSegments.map(s => s.end)).filter(Boolean);
    return { startDate: starts.sort()[0], endDate: ends.sort().slice(-1)[0] };
  }

  async function checkAdvisorAccess() {
    const advisorIds = allResolvedAdvisorIds();
    if (advisorIds.length === 0) return true;
    try {
      const res = await axios.get(`/schools/${school.id}/advisor-access`, { params: { advisor_ids: advisorIds.join(",") } });
      const missingId = advisorIds.find(id => res.data?.[id] === false);
      if (missingId) {
        const advisor = advisors.find(a => a.id === missingId);
        const { startDate, endDate } = schedulingWindow();
        setAdvisorAccessModal({ advisorId: missingId, advisorName: advisor?.full_name || advisor?.email || "", startDate, endDate });
        return false;
      }
      return true;
    } catch {
      return true; // non-fatal — the check itself failing shouldn't block sending
    }
  }

  async function handleSubmit() {
    const validationError = validate();
    if (validationError) { setError(validationError); return; }
    setError("");
    if (!(await checkAdvisorAccess())) return;
    if (hasProblems()) { setShowResolution(true); return; }
    await doSend();
  }

  async function doSend() {
    setSubmitting(true);
    try {
      const body = {
        ranges: ranges.map(r => ({
          date_segments: r.dateSegments.map(s => ({ start_date: s.start, end_date: s.end })),
          meeting_service_type: r.serviceType,
          duration_minutes: r.duration,
          advisor_ids: resolveRangeAdvisorIds(r, school),
          coordinator_type: r.serviceType === "gefen_current" && r.coordinatorType ? r.coordinatorType : null,
          participants: dedupeParticipants(r.participantKeys.flatMap(key => {
            if (key === COORDINATOR_PARTICIPANT_KEY) return coordinatorParticipants(school, r);
            const c = contacts.find(c => c.key === key);
            return c ? [{ key: c.key, name: c.name, email: c.email || null }] : [];
          })),
          stage_scope: r.stageScope || null,
          meeting_type: r.meetingType || "remote",
          allow_time_range_search: r.allowTimeRangeSearch,
          min_free_window_minutes: r.minFreeWindow,
          start_grid_minutes: r.startGrid,
          requested_upload_years: r.serviceType !== "current" ? (r.requestedUploadYears || [DEFAULT_ACADEMIC_YEAR]) : null,
        })),
      };
      const res = await axios.post(`/schools/${school.id}/meetings/direct-coordination`, body);
      setSentInfo({ bookingUrls: res.data.booking_urls || [] });
      onSent?.();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError((typeof detail === "string" ? detail : detail?.message) || "שליחת הבקשה נכשלה, נסה שוב");
    } finally {
      setSubmitting(false);
    }
  }

  if (advisorAccessModal) {
    return (
      <AdvisorAccessGrantModal
        allowPermanent={allowPermanentAccess}
        schoolId={school.id}
        advisorId={advisorAccessModal.advisorId}
        advisorName={advisorAccessModal.advisorName}
        mode={{ type: "range", startDate: advisorAccessModal.startDate, endDate: advisorAccessModal.endDate }}
        onGranted={async () => { setAdvisorAccessModal(null); if (await checkAdvisorAccess()) { if (hasProblems()) setShowResolution(true); else await doSend(); } }}
        onCancel={() => setAdvisorAccessModal(null)}
      />
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="direct-coord-title"
        onKeyDown={handleKeyDown} dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-2xl max-h-[85vh] overflow-y-auto flex flex-col gap-4">

        <h2 id="direct-coord-title" className="font-bold text-slate-900 text-lg">
          קביעת פגישה ע"י בית הספר - {school.name}
        </h2>

        {!sentInfo && blockedMeetingTypes(school, ["gefen", "current", "district"]).length > 0 && (
          <p className="text-sm rounded-lg bg-orange-50 text-orange-800 px-3 py-2">
            {ADVISOR_PENDING_LINK_MESSAGE}
          </p>
        )}

        {sentInfo ? (
          <div className="flex flex-col gap-3">
            <p role="status" className="text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-4 py-3">
              {sentInfo.bookingUrls.length > 1
                ? `הבקשה נשלחה בהצלחה — ${sentInfo.bookingUrls.length} מיילים נשלחו, מתאם/ת נפרד/ת לכל חטיבה/סוג פגישה.`
                : "הבקשה נשלחה למתאם/ת הפגישות בהצלחה."}
            </p>
            <div className="flex flex-col gap-2">
              {sentInfo.bookingUrls.map((url, i) => (
                <div key={url} className="flex flex-col gap-1">
                  <label htmlFor={`direct-coord-link-${i}`} className="text-xs font-medium text-slate-500">
                    {sentInfo.bookingUrls.length > 1 ? `קישור לגיבוי ${i + 1} (למקרה שהמייל לא הגיע)` : "קישור לגיבוי (למקרה שהמייל לא הגיע)"}
                  </label>
                  <input id={`direct-coord-link-${i}`} type="text" readOnly value={url}
                    onFocus={e => e.target.select()}
                    className="w-full text-xs border border-slate-200 rounded-lg px-3 py-2 bg-slate-50 text-slate-600" />
                </div>
              ))}
            </div>
            <div className="flex justify-end">
              <button type="button" onClick={onClose} className="btn-blue text-sm px-4 py-1.5">סגירה</button>
            </div>
          </div>
        ) : (
          <>
            <div className="flex flex-col gap-4">
              {ranges.map((r, idx) => (
                <div key={r.localId} className="border border-slate-200 rounded-xl p-4 flex flex-col gap-3 bg-white/60">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-semibold text-slate-700">פגישה {idx + 1}</span>
                    {ranges.length > 1 && (
                      <button type="button" onClick={() => removeRange(r.localId)} aria-label={`הסרת פגישה ${idx + 1}`}
                        className="text-slate-400 hover:text-red-500 text-sm">✕</button>
                    )}
                  </div>

                  <fieldset className="flex flex-col gap-1.5">
                    <legend className="text-xs font-medium text-slate-500">סוג פגישה</legend>
                    <div className="flex flex-wrap gap-2">
                      {ALL_SERVICE_TYPE_OPTIONS.filter(opt => opt.value !== "gefen_current" || gefenCurrentOffered).map(opt => (
                        <button key={opt.value} type="button"
                          aria-pressed={r.serviceType === opt.value}
                          onClick={() => updateRange(r.localId, {
                            serviceType: opt.value,
                            coordinatorType: "",
                            byServiceChoice: null,
                            ...(opt.value === "gefen_current" && gefenCurrentDefaultDuration() ? { duration: gefenCurrentDefaultDuration() } : {}),
                          })}
                          className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                            r.serviceType === opt.value
                              ? "bg-blue-600 border-blue-600 text-white font-semibold"
                              : "border-black text-slate-600 hover:bg-slate-50"
                          }`}>
                          {opt.label}
                        </button>
                      ))}
                      <button type="button"
                        aria-pressed={r.byServiceChoice === "ask" || r.byServiceChoice === "missing"}
                        disabled={!yearAdminData}
                        onClick={() => applyCardServiceType(r)}
                        className={`text-sm px-4 py-1.5 rounded-lg border transition-colors disabled:opacity-50 ${
                          r.byServiceChoice === "ask" || r.byServiceChoice === "missing"
                            ? "bg-blue-600 border-blue-600 text-white font-semibold"
                            : "border-black text-slate-600 hover:bg-slate-50"
                        }`}>
                        לפי סוג שירות בכרטיס בית ספר
                      </button>
                    </div>
                    {r.byServiceChoice === "applied" && (
                      <p className="text-[11px] text-slate-500">
                        {r.cardDurationMissing
                          ? `נבחר לפי סוג השירות בכרטיס בית הספר (${SERVICE_TYPE_LABELS[r.serviceType]}), עם היועץ המלווה מהכרטיס. בכרטיס חסר "זמן לפגישה" לסוג זה — בחרו משך ידנית.`
                          : "נבחר לפי סוג השירות בכרטיס בית הספר — גם היועץ ומשך הפגישה נלקחו מהכרטיס (אפשר לשנות)."}
                      </p>
                    )}
                    {r.byServiceChoice === "missing" && (
                      <p role="alert" className="text-[11px] text-red-600">
                        בכרטיס בית הספר לא הוגדר סוג שירות לשנת {DEFAULT_ACADEMIC_YEAR}. הגדירו אותו בכרטיס בית הספר (פרטי ליווי), או בחרו סוג פגישה כאן.
                      </p>
                    )}
                    {r.byServiceChoice === "ask" && (
                      <div className="flex flex-col gap-1.5 rounded-lg border border-blue-200 bg-blue-50/60 p-2.5">
                        <p className="text-xs text-slate-700">
                          סוג השירות בכרטיס הוא גפן+שוטף, ויועץ הגפן ויועץ השוטף שונים — איך לקבוע?
                        </p>
                        <div className="flex flex-wrap gap-2">
                          <button type="button" onClick={() => resolveGefenCurrentSplit(r, "separate")}
                            className="text-sm px-4 py-1.5 rounded-lg border border-black bg-white text-slate-700 hover:bg-slate-50">
                            פגישות נפרדות
                          </button>
                          <button type="button" onClick={() => resolveGefenCurrentSplit(r, "combined")}
                            className="text-sm px-4 py-1.5 rounded-lg border border-black bg-white text-slate-700 hover:bg-slate-50">
                            פגישה אחת עם כלל היועצים
                          </button>
                        </div>
                        <p className="text-[11px] text-slate-500">
                          נפרדות: פגישת גפן עם יועץ הגפן ופגישת שוטף עם יועץ השוטף, כל אחת במשך שלה. אחת: פגישת גפן+שוטף עם שני היועצים, במשך המצטבר.
                        </p>
                      </div>
                    )}
                  </fieldset>

                  {r.serviceType && r.serviceType !== "current" && (
                    <fieldset className="flex flex-col gap-1.5">
                      <legend className="text-xs font-medium text-slate-500">קבצים של אילו שנות לימוד תתבקש המנהלנית להעלות</legend>
                      <div className="flex gap-3">
                        {ACADEMIC_YEARS.map(year => (
                          <label key={year} className="flex items-center gap-1.5 text-sm text-slate-700 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={(r.requestedUploadYears || []).includes(year)}
                              onChange={() => {
                                const cur = new Set(r.requestedUploadYears || []);
                                if (cur.has(year)) cur.delete(year); else cur.add(year);
                                const next = Array.from(cur);
                                updateRange(r.localId, { requestedUploadYears: next.length ? next : [DEFAULT_ACADEMIC_YEAR] });
                              }}
                              className="w-4 h-4"
                            />
                            {year}
                          </label>
                        ))}
                      </div>
                    </fieldset>
                  )}

                  {school.stage === "sheshshnati" && ["gefen", "current", "gefen_current", "takuma"].includes(r.serviceType) && (
                    <fieldset className="flex flex-col gap-1.5">
                      <legend className="text-xs font-medium text-slate-500">חטיבה (בית ספר שש-שנתי)</legend>
                      <div className="flex gap-2">
                        {[{ value: "tichon", label: "תיכון" }, { value: "chativa", label: 'חט"ב' }].map(opt => (
                          <button key={opt.value} type="button"
                            aria-pressed={r.stageScope === opt.value}
                            onClick={() => updateRange(r.localId, { stageScope: opt.value })}
                            className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                              r.stageScope === opt.value
                                ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                : "border-black text-slate-600 hover:bg-slate-50"
                            }`}>
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </fieldset>
                  )}

                  <div className="flex flex-col gap-2">
                    {r.dateSegments.map((seg, segIdx) => {
                      const orderInvalid = !!(seg.start && seg.end && seg.start > seg.end);
                      const overlappingWith = seg.start && seg.end && !orderInvalid
                        ? r.dateSegments
                          .map((s, i) => ({ s, i }))
                          .filter(({ s, i }) => i !== segIdx && segmentsOverlap(seg, s))
                          .map(({ i }) => i + 1)
                        : [];
                      return (
                      <div key={seg.localId} className="flex flex-col gap-1">
                        {segIdx > 0 && (
                          <div className="relative group self-center">
                            <span className="text-xs font-bold text-blue-600 cursor-default">או</span>
                            <div className="pointer-events-none absolute bottom-full right-1/2 translate-x-1/2 mb-1 opacity-0 group-hover:opacity-100 transition-opacity bg-amber-400 text-amber-950 text-[11px] font-medium px-2.5 py-1.5 rounded-md shadow-lg whitespace-nowrap z-10">
                              בית הספר יתבקש לקבוע פגישה אחת בין התאריכים {r.dateSegments.filter(s => s.start && s.end).map(s => `${formatDateDMY(s.start)}-${formatDateDMY(s.end)}`).join(" או ")}
                            </div>
                          </div>
                        )}
                        <div className="grid grid-cols-2 gap-3 items-end">
                          <div className="flex flex-col gap-1">
                            <label htmlFor={`dc-start-${seg.localId}`} className="text-xs font-medium text-slate-500">מתאריך</label>
                            <DirectStyleDateInput id={`dc-start-${seg.localId}`} value={seg.start}
                              onChange={v => updateDateSegment(r.localId, seg.localId, { start: v })} />
                          </div>
                          <div className="flex items-end gap-2">
                            <div className="flex flex-col gap-1 flex-1">
                              <label htmlFor={`dc-end-${seg.localId}`} className="text-xs font-medium text-slate-500">עד תאריך</label>
                              <DirectStyleDateInput id={`dc-end-${seg.localId}`} value={seg.end}
                                onChange={v => updateDateSegment(r.localId, seg.localId, { end: v })} invalid={orderInvalid} />
                            </div>
                            {r.dateSegments.length > 1 && (
                              <button type="button" onClick={() => removeDateSegment(r.localId, seg.localId)}
                                aria-label={`הסרת טווח תאריכים ${segIdx + 1}`}
                                className="text-slate-400 hover:text-red-500 text-sm h-[30px]">✕</button>
                            )}
                          </div>
                        </div>
                        {orderInvalid && (
                          <p role="alert" className="text-[11px] text-red-600">
                            לא ניתן לבחור בשדה "עד תאריך" מועד המוקדם מהשדה "מתאריך". אנא תקנו את טווח התאריכים.
                          </p>
                        )}
                        {overlappingWith.length > 0 && (
                          <p className="text-[11px] text-amber-600">
                            לתשומת לבכם: קיימת חפיפה עם טווח תאריכים {overlappingWith.join(", ")}.
                          </p>
                        )}
                      </div>
                      );
                    })}
                    {r.dateSegments.length < MAX_DATE_SEGMENTS && (
                      <button type="button" onClick={() => addDateSegment(r.localId)}
                        className="text-xs text-blue-600 hover:underline self-start">
                        + הוסף טווח תאריכים
                      </button>
                    )}
                  </div>

                  {r.serviceType === "gefen_current" && (() => {
                    const coords = gefenCurrentCoordinators(school, r.stageScope);
                    if (!coordinatorsDiffer(coords)) return null;
                    return (
                      <fieldset className="flex flex-col gap-1.5">
                        <legend className="text-xs font-medium text-slate-500">
                          לגפן ולשוטף מוגדרים אחראי/ות תיאום שונים — למי לשלוח את בקשת התיאום? <span className="text-red-600">(שדה חובה)</span>
                        </legend>
                        <div className={`flex flex-wrap gap-2 ${error && !r.coordinatorType ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                          {["gefen", "current"].map(type => (
                            <button key={type} type="button"
                              aria-pressed={r.coordinatorType === type}
                              onClick={() => updateRange(r.localId, { coordinatorType: type })}
                              className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                                r.coordinatorType === type
                                  ? "bg-blue-600 border-blue-600 text-white font-semibold"
                                  : "border-black text-slate-600 hover:bg-slate-50"
                              }`}>
                              {coords[type].name} ({COORDINATOR_TYPE_LABELS[type]})
                            </button>
                          ))}
                        </div>
                      </fieldset>
                    );
                  })()}

                  {r.advisorMode !== "manual" && r.serviceType && advisorChoiceParts(r.serviceType, school).filter(p => p.ids.length > 1).map(({ part, ids }) => {
                    const chosen = chosenPartIds(r, part, ids);
                    const allChosen = chosen.length === ids.length;
                    const missing = !chosen.length;
                    const nameOf = id => {
                      const a = advisors.find(x => x.id === id)
                        || [...(school.advisors_gefen || []), ...(school.advisors_current || []), ...(school.advisors_district || [])].find(x => x.id === id);
                      return a?.full_name || a?.email || "יועץ";
                    };
                    const pick = value => updateRange(r.localId, { advisorChoices: { ...r.advisorChoices, [part]: value } });
                    return (
                      <fieldset key={part} className="flex flex-col gap-1.5 rounded-lg border border-blue-200 bg-blue-50/60 p-2.5">
                        <legend className="sr-only">בחירת יועץ מלווה ל{ADVISOR_CHOICE_PART_LABELS[part]}</legend>
                        <p className="text-xs text-slate-700">
                          לבית הספר מוגדרים <b>{ids.length} יועצים מלווים ל{ADVISOR_CHOICE_PART_LABELS[part]}</b>
                          {school.stage === "sheshshnati" && r.stageScope === "tichon" ? " (פגישת התיכון)" : school.stage === "sheshshnati" && r.stageScope === "chativa" ? ' (פגישת החט"ב)' : ""}.
                          {" "}עבור מי לקבוע את הפגישה? <span className="text-red-600">(שדה חובה)</span>
                        </p>
                        <div className={`flex flex-wrap gap-2 ${error && missing ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                          {ids.map(id => {
                            const selected = !allChosen && chosen.length === 1 && chosen[0] === id;
                            return (
                              <button key={id} type="button" aria-pressed={selected} onClick={() => pick([id])}
                                className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                                  selected ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black bg-white text-slate-700 hover:bg-slate-50"
                                }`}>
                                {nameOf(id)}
                              </button>
                            );
                          })}
                          <button type="button" aria-pressed={allChosen} onClick={() => pick(ids)}
                            className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                              allChosen ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black bg-white text-slate-700 hover:bg-slate-50"
                            }`}>
                            כלל היועצים המלווים — פגישה אחת עם כולם
                          </button>
                        </div>
                        <p className="text-[11px] text-slate-500">בבחירת כלל היועצים, בית הספר יוכל לבחור רק מועדים שבהם כולם פנויים.</p>
                      </fieldset>
                    );
                  })}

                  <div className="grid grid-cols-3 gap-3">
                    <div className="flex flex-col gap-1">
                      <label htmlFor={`dc-advisor-${r.localId}`} className="text-xs font-medium text-slate-500">יועץ מבצע</label>
                      <select id={`dc-advisor-${r.localId}`}
                        value={r.advisorMode === "manual" ? (r.advisorId || "") : "__default__"}
                        onChange={e => {
                          const v = e.target.value;
                          if (v === "__default__") updateRange(r.localId, { advisorMode: "default", advisorId: "" });
                          else updateRange(r.localId, { advisorMode: "manual", advisorId: v });
                        }}
                        className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                        <option value="__default__">
                          {r.serviceType ? `יועץ מלווה [${ALL_SERVICE_TYPE_OPTIONS.find(o => o.value === r.serviceType)?.label}]` : "יועץ מלווה"}
                        </option>
                        {advisors.map(a => <option key={a.id} value={a.id}>{a.full_name || a.email}</option>)}
                      </select>
                    </div>
                    <div className="flex flex-col gap-1">
                      <label htmlFor={`dc-duration-${r.localId}`} className="text-xs font-medium text-slate-500">משך הפגישה</label>
                      <select id={`dc-duration-${r.localId}`} value={r.duration}
                        onChange={e => updateRange(r.localId, { duration: Number(e.target.value) })}
                        className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                        {DURATION_OPTIONS.map(d => <option key={d} value={d}>{formatDuration(d)}</option>)}
                      </select>
                      {r.serviceType === "gefen_current" && gefenCurrentMissingDurations().length > 0 && (
                        <p className="text-[11px] text-amber-600">
                          חסר "זמן לפגישה" [{gefenCurrentMissingDurations().join(" ו")}] בכרטיס בית הספר — יש לבחור משך ידנית.
                        </p>
                      )}
                      {r.serviceType === "gefen_current" && (yearAdminData?.meeting_duration_gefen || 0) + (yearAdminData?.meeting_duration_current || 0) > MAX_DURATION && (
                        <p className="text-[11px] text-amber-600">
                          סכום הזמנים בכרטיס עולה על {formatDuration(MAX_DURATION)} — נבחר המשך המרבי.
                        </p>
                      )}
                    </div>
                    <div className="flex flex-col gap-1">
                      <label htmlFor={`dc-location-${r.localId}`} className="text-xs font-medium text-slate-500">מיקום הפגישה</label>
                      <select id={`dc-location-${r.localId}`} value={r.meetingType || "remote"}
                        onChange={e => updateRange(r.localId, { meetingType: e.target.value })}
                        className="text-sm border border-black rounded-lg px-2.5 py-1.5 w-full">
                        {MEETING_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                    </div>
                  </div>

                  <fieldset className="flex flex-col gap-1.5">
                    <legend className="text-xs font-medium text-slate-500">משתתפים מצד בית הספר</legend>
                    {r.participantsFromCard && (
                      <p className="text-xs text-blue-700">סומנו לפי המשתתפים הקבועים בכרטיס בית הספר (תוכנית העבודה). אפשר לשנות.</p>
                    )}
                    {contacts.length === 0 ? (
                      <p className="text-xs text-slate-400">לא הוגדרו אנשי קשר לבית הספר</p>
                    ) : (
                      <div className="flex flex-wrap gap-2">
                        {r.serviceType && (() => {
                          const typeLabel = ALL_SERVICE_TYPE_OPTIONS.find(o => o.value === r.serviceType)?.label;
                          const resolved = coordinatorParticipants(school, r);
                          return (
                            <label className="flex items-center gap-1.5 text-sm border border-black rounded-lg px-2.5 py-1.5 cursor-pointer hover:bg-slate-50">
                              <input type="checkbox" checked={r.participantKeys.includes(COORDINATOR_PARTICIPANT_KEY)}
                                onChange={() => toggleParticipant(r.localId, COORDINATOR_PARTICIPANT_KEY)}
                                className="w-3.5 h-3.5 rounded accent-blue-600" />
                              <span>
                                מתאם פגישות [{typeLabel}]
                                {resolved.length > 0
                                  ? ` — ${resolved.map(p => `${p.name} (${p.role_label}${p.email ? "" : ", אין מייל, לא יקבל תזכורת"})`).join(", ")}`
                                  : coordinatorParticipantSlots(school, r).length > 0 && <span className="text-slate-400"> — לא הוגדר בכרטיס</span>}
                              </span>
                            </label>
                          );
                        })()}
                        {contacts.map(c => (
                          <label key={c.key} className="flex items-center gap-1.5 text-sm border border-black rounded-lg px-2.5 py-1.5 cursor-pointer hover:bg-slate-50">
                            <input type="checkbox" checked={r.participantKeys.includes(c.key)}
                              onChange={() => toggleParticipant(r.localId, c.key)}
                              className="w-3.5 h-3.5 rounded accent-blue-600" />
                            <span>{c.name} ({c.label})</span>
                          </label>
                        ))}
                      </div>
                    )}
                  </fieldset>

                  <fieldset className="flex flex-col gap-1.5">
                    <legend className="text-xs font-medium text-slate-500">
                      האם לאפשר לבית הספר אפשרויות נוספות לשעת הפגישה במקום השעה הפנויה המוקדמת ביותר? <span className="text-red-600">(שדה חובה)</span>
                    </legend>
                    <div className={`flex gap-2 ${error && r.allowTimeRangeSearch === null ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : ""}`}>
                      {[{ value: true, label: "כן" }, { value: false, label: "לא" }].map(opt => (
                        <button key={String(opt.value)} type="button"
                          aria-pressed={r.allowTimeRangeSearch === opt.value}
                          onClick={() => updateRange(r.localId, { allowTimeRangeSearch: opt.value })}
                          className={`text-sm px-4 py-1.5 rounded-lg border transition-colors ${
                            r.allowTimeRangeSearch === opt.value
                              ? "bg-blue-600 border-blue-600 text-white font-semibold"
                              : "border-black text-black hover:bg-slate-50"
                          }`}>
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </fieldset>

                  <EfficientCalendarFields
                    idPrefix={`dc-${r.localId}`}
                    minFreeWindow={r.minFreeWindow}
                    startGrid={r.startGrid}
                    onMinFreeWindowChange={v => updateRange(r.localId, { minFreeWindow: v })}
                    onStartGridChange={v => updateRange(r.localId, { startGrid: v })}
                    showErrors={!!error}
                  />
                </div>
              ))}
            </div>

            <button type="button" onClick={() => setRanges(prev => [...prev, newRange()])}
              className="text-sm text-blue-600 hover:underline self-start">
              + הוספת פגישה נוספת (טווח תאריכים נוסף)
            </button>

            {error && <p role="alert" className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-4 py-2">{error}</p>}

            <div className="flex items-center gap-2 justify-end mt-1">
              <button type="button" onClick={onClose} disabled={submitting} className="btn-ghost text-sm px-4 py-1.5 disabled:opacity-40">ביטול</button>
              <button type="button" onClick={handleSubmit} disabled={submitting}
                className="btn-blue text-sm px-4 py-1.5 disabled:opacity-40 disabled:cursor-not-allowed">
                {submitting ? "שולח..." : "שליחת בקשה"}
              </button>
            </div>
          </>
        )}
      </div>

      {showResolution && (
        <DirectCoordinationResolutionModal
          school={school}
          neededSlots={neededCoordinatorSlots()}
          participantRoleKeysNeeded={participantRoleKeysNeeded()}
          onSchoolUpdate={patch => setSchool(prev => ({ ...prev, ...patch }))}
          onClose={() => setShowResolution(false)}
          onProceed={async () => { setShowResolution(false); await doSend(); }}
        />
      )}
    </div>
  );
}
