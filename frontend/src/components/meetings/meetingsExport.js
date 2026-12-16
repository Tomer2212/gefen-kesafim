import axios from "axios";
import {
  MEETING_TYPE_OPTIONS, MEETING_SERVICE_TYPE_OPTIONS, STATUS_MAP,
  formatMeetingDate, formatActualDuration, sumOfflineSeconds,
} from "./constants";

// Every meetings download (Excel + PDF) of every meetings tab goes through here, so the files
// look the same wherever they come from. Values are the ones the table shows (MeetingRow).

const statusLabel = m => STATUS_MAP[m.status]?.label || m.status || "";
const advisorsText = m => (m.advisor_profiles || []).map(p => p.full_name || p.email).join(", ");
const participantsText = m => (m.participants || []).map(p => p.name).filter(Boolean).join(", ");
const locationLabel = m => MEETING_TYPE_OPTIONS.find(o => o.value === m.meeting_type)?.label || m.meeting_type || "";
const serviceTypeLabel = m => MEETING_SERVICE_TYPE_OPTIONS.find(o => o.value === m.meeting_service_type)?.label || m.meeting_service_type || "";

function actualDurations(m) {
  const calls = m.calls_duration_seconds || 0;
  const offline = sumOfflineSeconds(m.offline_work_entries);
  return { calls, offline, total: calls + offline };
}

// Per school: name as in the national directory (else the org's own), symbol, ownership,
// district — from the server, which answers only the caller's org schools.
export async function fetchMeetingsSchoolInfo(meetings) {
  const ids = [...new Set(meetings.map(m => m.school_id).filter(Boolean))];
  if (!ids.length) return {};
  const res = await axios.post("/schools/meetings/export-info", { school_ids: ids });
  return res.data || {};
}

const SCHOOL_HEADERS = [
  "תאריך", "סטטוס", "שם בית הספר", "סמל מוסד", "בעלות", "מחוז",
  "שעת התחלה מתוכננת", "שעת סיום מתוכננת", "יועץ מבצע", "משתתפים מבית הספר",
  "מיקום", "סוג", "משך שיחות", "משך אופליין", 'סה"כ שהושקע',
];

// The school meetings file (admin, personal area, school card).
export function schoolMeetingsTable(meetings, info) {
  const rows = meetings.map(m => {
    const s = info[m.school_id] || {};
    const d = actualDurations(m);
    return [
      formatMeetingDate(m.meeting_date),
      statusLabel(m),
      s.name || m.school_name || "",
      s.symbol ?? m.school_symbol ?? "",
      s.authority || "",
      s.district || "",
      m.start_time || "",
      m.end_time || "",
      advisorsText(m),
      participantsText(m),
      locationLabel(m),
      serviceTypeLabel(m),
      formatActualDuration(d.calls),
      formatActualDuration(d.offline),
      formatActualDuration(d.total),
    ];
  });
  return { headers: SCHOOL_HEADERS, rows, boldColumns: [SCHOOL_HEADERS.length - 1] };
}

export async function buildSchoolMeetingsTable(meetings) {
  return schoolMeetingsTable(meetings, await fetchMeetingsSchoolInfo(meetings));
}

// A district / ownership card's file: its name first ("מחוז" = "חיפה" / "בעלות" = "עירית קרית גת").
export function entityMeetingsTable(meetings, { label, value }) {
  const headers = [
    label, "תאריך", "סטטוס", "התחלה", "סיום", "יועץ מבצע", "משתתפים", "מיקום", "סוג",
    "תחילת שיחה", "משך שיחות", "משך אופליין", 'סה"כ שהושקע',
  ];
  const rows = meetings.map(m => {
    const d = actualDurations(m);
    return [
      value,
      formatMeetingDate(m.meeting_date),
      statusLabel(m),
      m.start_time || "",
      m.end_time || "",
      advisorsText(m),
      participantsText(m),
      locationLabel(m),
      serviceTypeLabel(m),
      m.calls_start_time || "",
      formatActualDuration(d.calls),
      formatActualDuration(d.offline),
      formatActualDuration(d.total),
    ];
  });
  return { headers, rows, boldColumns: [] };
}

function saveBlob(data, type, fileName) {
  const url = URL.createObjectURL(new Blob([data], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  a.click();
  URL.revokeObjectURL(url);
}

// Built on the server: the browser's xlsx library can't write bold cells. Throws on failure.
export async function downloadTableExcel({ headers, rows, boldColumns }, { fileName = "פגישות", sheetName = "פגישות" } = {}) {
  const res = await axios.post(
    "/schools/export-xlsx",
    { headers, rows, bold_columns: boldColumns || [], sheet_name: sheetName },
    { responseType: "blob" },
  );
  saveBlob(res.data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", `${fileName}.xlsx`);
}

export async function downloadTablePdf({ headers, rows }, { title, fileName = "פגישות" } = {}) {
  const res = await axios.post("/schools/export-pdf", { title: title || "פגישות", headers, rows }, { responseType: "blob" });
  saveBlob(res.data, "application/pdf", `${fileName}.pdf`);
}

// Excel sheet names can't hold \ / ? * [ ] : and file names shouldn't either.
export function safeExportName(text) {
  return String(text || "").replace(/[\\/?*[\]:"<>|]/g, "").replace(/\s+/g, " ").trim();
}
