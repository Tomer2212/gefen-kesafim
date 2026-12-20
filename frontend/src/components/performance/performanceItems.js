import { callSchoolCards, computeEndTimeIso } from "../calls/CallRow";

// Shared by ניהול → ביצועים and אזור אישי → ראשי: server rows → PerformanceDayCard items, keyed
// by "YYYY-MM-DD". Both screens must draw the same data the same way, so the mapping lives here.

function pad(n) { return String(n).padStart(2, "0"); }
function localDate(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function timeFromIso(iso) {
  const d = new Date(iso);
  return isNaN(d) ? null : `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function dateKeyFromIso(iso) {
  const d = new Date(iso);
  return isNaN(d) ? null : localDate(d);
}
function push(byDate, key, item) {
  if (!byDate[key]) byDate[key] = [];
  byDate[key].push(item);
}

export function addCallItems(byDate, calls) {
  for (const call of calls || []) {
    const dateKey = dateKeyFromIso(call.start_time);
    const startHM = timeFromIso(call.start_time);
    const endHM = timeFromIso(computeEndTimeIso(call.start_time, call.duration_seconds));
    if (!dateKey || !startHM || !endHM) continue;
    push(byDate, dateKey, {
      id: `call-${call.call_id}`,
      startHM, endHM, kind: "call", editable: false,
      subject: call.contact_name || callSchoolCards(call)[0]?.name || "שיחה",
      call: {
        contactName: call.contact_name,
        contactRole: call.contact_role,
        schoolName: callSchoolCards(call).map(c => c.name).join(" / ") || (call.candidate_schools || []).map(s => s.name).filter(Boolean).join(" / "),
        durationSeconds: call.duration_seconds || 0,
      },
    });
  }
  return byDate;
}

export function addOfflineItems(byDate, entries) {
  for (const entry of entries || []) {
    if (!entry.entry_date || !entry.start_time || !entry.end_time) continue;
    push(byDate, entry.entry_date, {
      id: `offline-${entry.entry_id}`,
      startHM: entry.start_time, endHM: entry.end_time, kind: "offline",
      subject: entry.notes || `עבודה עצמאית - ${entry.school_name || ""}`,
      editable: false,
    });
  }
  return byDate;
}

// "עבודה כללית" — rows of /performance/office-work ({id, event_date, …, title, details}) or the
// personal calendar's office items ({local_id, date, start, end, subject, details}).
export function addOfficeItems(byDate, entries) {
  for (const e of entries || []) {
    const date = e.event_date || e.date;
    const startHM = e.start_time || e.start;
    const endHM = e.end_time || e.end;
    if (!date || !startHM || !endHM) continue;
    push(byDate, date, {
      id: `office-${e.local_id || e.id}`,
      localId: e.local_id || e.id,
      startHM, endHM, kind: "office",
      subject: e.title || e.subject || "עבודה כללית",
      details: e.details || "",
      date,
    });
  }
  return byDate;
}
