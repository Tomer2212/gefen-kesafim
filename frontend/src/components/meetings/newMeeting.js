import axios from "axios";
import { buildSchoolContacts } from "./schoolContacts";
import { cardMeetingContacts } from "../../constants/meetingParticipants";
import { defaultMeetingServiceType, personalDefaultServiceType } from "./constants";

// Creates a meeting the way "הוסף פגישה" in אזור אישי does (the current user as performing
// advisor, the school's card service type, a six-year school's principal per division) — shared
// by PersonalMeetingsTab and the "ראשי" calendar. `prefill` = {meeting_date, start_time, end_time?}
// from a calendar slot; with no end_time the meeting gets the card's length for its type (else an hour).
// Returns the new meeting row (with the school's display fields), or throws.
export async function createPersonalMeeting(school, stageScope, { role, userId, academicYear, prefill = null }) {
  let yearData = null;
  try {
    const yad = await axios.get(`/schools/${school.id}/year-admin-data`, { params: { academic_year: academicYear } });
    yearData = yad.data || null;
  } catch {
    // non-fatal — meeting creation proceeds without a pre-filled service type
  }
  const schoolServiceType = yearData?.service_type || null;
  // For a six-year school, "תיכון בלבד"/"חט"ב בלבד" pre-fill the relevant principal as
  // the default participant; "שניהם יחד" leaves participants empty for manual selection.
  const contacts = buildSchoolContacts(school);
  let participants = [];
  if (stageScope === "tichon") {
    const c = contacts.find(x => x.key === "principal");
    if (c) participants = [c];
  } else if (stageScope === "chativa") {
    const c = contacts.find(x => x.key === "principal_chativa") || contacts.find(x => x.key === "principal");
    if (c) participants = [c];
  }
  // An advisor's default "סוג" reflects only what *they* personally are the designated
  // advisor for at this school (never the school's full, possibly combined, configured
  // type) — same rule as SchoolPage.jsx's createMeetingRow.
  const meetingServiceType = role === "advisor"
    ? personalDefaultServiceType(schoolServiceType, userId, {
        gefenAdvisors: school.advisors_gefen || [], currentAdvisors: school.advisors_current || [], districtAdvisors: school.advisors_district || [],
      })
    : defaultMeetingServiceType(schoolServiceType);
  ({ participants } = withCardParticipants(school, yearData, meetingServiceType, stageScope, participants));
  const payload = {
    status: "scheduled", meeting_type: "remote",
    meeting_service_type: meetingServiceType,
    advisor_ids: userId ? [userId] : [], participants,
    primary_contact_key: defaultPrimaryContactKey(participants),
    academic_year: academicYear,
    ...(stageScope === "tichon" || stageScope === "chativa" || stageScope === "both" ? { stage_scope: stageScope } : {}),
  };
  if (prefill?.meeting_date) {
    payload.meeting_date = prefill.meeting_date;
    if (prefill.start_time) {
      payload.start_time = prefill.start_time;
      payload.end_time = prefill.end_time || addMinutes(prefill.start_time, cardMeetingLength(yearData, meetingServiceType));
    }
  }
  const res = await axios.post(`/schools/${school.id}/meetings`, payload, { headers: { "X-Client-Surface": "personal" } });
  return {
    ...res.data, advisor_profiles: [], school_name: school.name, school_symbol: school.symbol, school_city: school.city,
    school_district: school.district, school_authority: school.authority, school_client_type: school.client_type || "school",
  };
}

// The card's "משתתפים קבועים" of the meeting's type (its work plan, constants/meetingParticipants.js)
// replace the default participants of a new meeting — none set = the default (the principal per
// division) stays. Shared with SchoolPage's createMeetingRow.
export function withCardParticipants(school, yearData, serviceType, stageScope, fallback) {
  const fromCard = cardMeetingContacts(school, yearData?.meeting_participants_effective, serviceType,
    stageScope === "tichon" || stageScope === "chativa" ? stageScope : null);
  return { participants: fromCard || fallback, fromCard: !!fromCard };
}

// The person a meeting's Outlook subject names: the principal when exactly one is invited, else
// the only participant (MeetingRow's rule; several others = asked in the row).
export function defaultPrimaryContactKey(participants) {
  const principals = participants.filter(p => p.key === "principal" || p.key === "principal_chativa");
  if (principals.length === 1) return principals[0].key;
  return participants.length === 1 ? participants[0].key : null;
}

// The card's meeting length ("משך פגישה") for the type, in minutes; a combined גפן+שוטף meeting
// takes the longer of the two. 60 when the card has none.
function cardMeetingLength(yearData, serviceType) {
  const parts = serviceType === "gefen_current" ? ["gefen", "current"] : [serviceType];
  const lengths = parts.map(p => Number(yearData?.[`meeting_duration_${p}`]) || 0).filter(n => n > 0);
  return lengths.length ? Math.max(...lengths) : 60;
}

function addMinutes(hm, minutes) {
  const [h, m] = hm.split(":").map(Number);
  const total = Math.min(h * 60 + m + minutes, 23 * 60 + 59);
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}
