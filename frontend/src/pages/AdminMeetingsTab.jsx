import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { defaultPrimaryContactKey, withCardParticipants } from "../components/meetings/newMeeting";
import axios from "axios";
import { DeleteMeetingModal } from "../components/meetings/DeleteMeetingModal";
import { MeetingsTable } from "../components/meetings/MeetingsTable";
import { MeetingSummaryModal } from "../components/meetings/MeetingSummaryModal";
import { SchoolPickerModal, SchoolPickerPopover, meetingSchoolLabel } from "../components/meetings/SchoolPickerCell";
import MeetingsExportButtons from "../components/meetings/MeetingsExportButtons";
import { buildSchoolMeetingsTable } from "../components/meetings/meetingsExport";
import { StageScopeModal } from "../components/meetings/StageScopeModal";
import { DirectCoordinationModal } from "../components/meetings/DirectCoordinationModal";
import AdvisorAccessGrantModal from "../components/meetings/AdvisorAccessGrantModal";
import MeetingAutomationsModal from "../components/meetings/MeetingAutomationsModal";
import BlockedDatesModal from "../components/meetings/BlockedDatesModal";
import ImportMeetingsModal from "../components/meetings/ImportMeetingsModal";
import ImportValueMappingModal from "../components/meetings/ImportValueMappingModal";
import { AdvisorFinderModal } from "../components/meetings/AdvisorFinderModal";
import { MEETING_STATUS_OPTIONS, MEETING_TYPE_OPTIONS, MEETING_SERVICE_TYPE_OPTIONS, formatMeetingDate, defaultMeetingServiceType, resolveDefaultAdvisorIds } from "../components/meetings/constants";
import { AcademicYearSelector } from "../components/AcademicYearSelector";
import { DEFAULT_ACADEMIC_YEAR, getAcademicYearStartDate } from "../constants/academicYears";
import { getMissingCriticalFields, isMeetingIncomplete } from "../components/meetings/meetingCompleteness";
import { buildSchoolContacts } from "../components/meetings/schoolContacts";
import { useMeetingsPolling } from "../hooks/useMeetingsPolling";
import { useAiSummaryEnabled } from "../hooks/useAiSummaryEnabled";
import { mergeMeetingsSilently, recentDateBounds, visibleDateBounds } from "../components/meetings/mergeMeetings";
import { useMeetingNotes } from "../context/MeetingNotesContext";
import { useMeetingDirectorySchools } from "../hooks/useMeetingDirectorySchools";
import DateField from "../components/DateField";

// Local (Asia/Jerusalem) date, computed on each call — toISOString() is UTC and would show
// yesterday between midnight and 02:00/03:00, and a module-level constant goes stale overnight.
function todayLocal() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
// The date range defaults to today only (both ends). A range the user picked is kept for the
// rest of the day; on the first entry of a new day it is reset to today (other restored
// filters, e.g. status, are kept) — see `savedOn` in the saved state.
function buildDefaultFilters() {
  const today = todayLocal();
  return { status: "scheduled", date_from: today, date_to: today, advisor_id: null, school_id: null };
}
const SS_KEY = "admin_meetings_ui_state";

const INPUT_CLS = "text-sm border border-slate-200 rounded-lg px-2.5 py-1.5 outline-none focus:border-blue-400 bg-white";
const ACTIVE_INPUT_CLS = " border-blue-400 ring-1 ring-blue-300 bg-blue-50/50";

// Subtle "this field is currently filtering the list" indicator — blue label text + a small
// dot, reused by every filter field in the base and advanced panels. Deliberately mirrors the
// existing badge language already used on the "סינון מתקדם" toggle button, just per-field.
function FilterLabel({ htmlFor, active, children }) {
  return (
    <label htmlFor={htmlFor} className={`flex items-center gap-1 text-xs font-medium mb-1 ${active ? "text-blue-600" : "text-slate-500"}`}>
      {children}
      {active && <span aria-hidden="true" className="inline-block w-1.5 h-1.5 rounded-full bg-blue-500" />}
    </label>
  );
}

function readSavedState() {
  try { return JSON.parse(sessionStorage.getItem(SS_KEY) || "null"); } catch { return null; }
}
function saveState(state) {
  try { sessionStorage.setItem(SS_KEY, JSON.stringify(state)); } catch { /* ignore */ }
}

const AdminMeetingsTab = forwardRef(function AdminMeetingsTab({ users, loadingUsers, loadUsers, canDeleteMeetings, onIncompleteChange, myRole, myUserId, canEditAutomations, manageOthers = true }, ref) {
  const saved = readSavedState();

  const [meetings, setMeetings] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [academicYear, setAcademicYear] = useState(DEFAULT_ACADEMIC_YEAR);
  const [filters, setFilters] = useState(() => {
    const defaults = buildDefaultFilters();
    if (!saved?.filters) return defaults;
    if (saved.savedOn === defaults.date_from) return saved.filters;
    return { ...saved.filters, date_from: defaults.date_from, date_to: defaults.date_to };
  });
  const [showAdvanced, setShowAdvanced] = useState(saved?.showAdvanced ?? false);
  const [search] = useState("");

  // Client-side text filters
  const [nameFilter, setNameFilter] = useState(saved?.nameFilter ?? "");
  const [symbolFilter, setSymbolFilter] = useState(saved?.symbolFilter ?? "");
  const [cityFilter, setCityFilter] = useState(saved?.cityFilter ?? "");
  const [districtFilter, setDistrictFilter] = useState(saved?.districtFilter ?? "");

  const [schools, setSchools] = useState([]);
  const [loadingSchools, setLoadingSchools] = useState(true);
  const [schoolsLoaded, setSchoolsLoaded] = useState(false);
  useMeetingDirectorySchools(meetings, schools, setSchools, schoolsLoaded);

  const [selectable, setSelectable] = useState(false);
  const [selectedIds, setSelectedIds] = useState({});
  // Rows the table shows after its header filters/sort (see exportMeetings).
  const [tableShownMeetings, setTableShownMeetings] = useState([]);
  const { openMeetingNotes } = useMeetingNotes();
  function openMeetingNotesFor(meeting) {
    openMeetingNotes({
      meetingId: meeting.id,
      schoolId: meeting.school_id,
      schoolName: meeting.school_name,
      schoolAuthority: meeting.school_authority,
      schoolSymbol: meeting.school_symbol,
    });
  }
  const [summaryModalFor, setSummaryModalFor] = useState(null);
  const [showCalendarColumn, setShowCalendarColumn] = useState(false);
  const [schoolPickerFor, setSchoolPickerFor] = useState(null);
  const [pendingScopeSchool, setPendingScopeSchool] = useState(null);
  const [directCoordSchool, setDirectCoordSchool] = useState(null);
  const [bulkDeleteConfirm, setBulkDeleteConfirm] = useState(false);
  const [automationsModalOpen, setAutomationsModalOpen] = useState(false);
  const [blockedDatesOpen, setBlockedDatesOpen] = useState(false);
  const showAutomationsButton = myRole === "owner" || canEditAutomations;
  const showImportMeetingsButton = myRole === "owner" || myRole === "manager";
  // "איתור יועץ" books a meeting for the advisor found — so an advisor (through "הרשאות ניהול")
  // gets it only with "עריכת פגישות של יועצים אחרים", like "תיאום עצמי".
  const showAdvisorFinderButton = showAutomationsButton || (myRole === "advisor" && manageOthers);
  const [advisorFinderOpen, setAdvisorFinderOpen] = useState(false);
  const [importMeetingsOpen, setImportMeetingsOpen] = useState(false);
  const [valueMappingOpen, setValueMappingOpen] = useState(false);

  // Status reminder states
  const [alreadySentModal, setAlreadySentModal] = useState(null); // { meeting, lastSentAt, recipients }
  const [reminderToasts, setReminderToasts] = useState([]);
  function addReminderToast(msg) {
    const id = Date.now();
    setReminderToasts(prev => [...prev, { id, msg }]);
    setTimeout(() => setReminderToasts(prev => prev.filter(t => t.id !== id)), 3000);
  }

  const sessionCreatedMeetingIdsRef = useRef(new Set());
  const incompleteSessionMeetings = meetings.filter(m =>
    sessionCreatedMeetingIdsRef.current.has(m.id) && isMeetingIncomplete(m, { requireSchool: true, requireAdvisor: true })
  );
  const hasIncompleteMeetings = incompleteSessionMeetings.length > 0;

  useEffect(() => {
    onIncompleteChange?.(hasIncompleteMeetings);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasIncompleteMeetings]);

  useImperativeHandle(ref, () => ({
    getMissingFields: () =>
      [...new Set(incompleteSessionMeetings.flatMap(m => getMissingCriticalFields(m, { requireSchool: true, requireAdvisor: true })))],
    discardIncompleteMeetings: async () => {
      const ids = incompleteSessionMeetings.map(m => m.id);
      for (const id of ids) {
        const m = meetings.find(x => x.id === id);
        if (!m) continue;
        try { await axios.delete(`/schools/${m.school_id}/meetings/${id}`, { params: { discard_draft: true } }); } catch { /* best-effort */ }
      }
      setMeetings(prev => prev.filter(m => !ids.includes(m.id)));
      ids.forEach(id => sessionCreatedMeetingIdsRef.current.delete(id));
    },
    // Applies a read-only display filter coming from the "סוכן ניהול" chat widget — never
    // creates/updates/deletes meetings or touches the Outlook sync flow, only re-runs the
    // existing GET /schools/meetings/all query with different filter params (same as manual
    // filter UI use) and updates the client-side text filters.
    applyAgentFilters: (filterObj) => {
      const next = {
        ...buildDefaultFilters(),
        ...filters,
        ...(filterObj?.status !== undefined ? { status: filterObj.status } : {}),
        ...(filterObj?.date_from !== undefined ? { date_from: filterObj.date_from } : {}),
        ...(filterObj?.date_to !== undefined ? { date_to: filterObj.date_to } : {}),
        ...(filterObj?.advisor_id !== undefined ? { advisor_id: filterObj.advisor_id } : {}),
        ...(filterObj?.school_id !== undefined ? { school_id: filterObj.school_id } : {}),
      };
      setFilters(next);
      if (filterObj?.search !== undefined) setNameFilter(filterObj.search || "");
      loadAllMeetings(next);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [incompleteSessionMeetings, meetings, filters]);

  async function loadAllMeetings(activeFilters, year = academicYear, { silent } = {}) {
    if (!silent) setLoading(true);
    if (!silent) setError("");
    try {
      const params = {};
      if (activeFilters.status) params.status = activeFilters.status;
      if (!silent) {
        if (activeFilters.date_from) params.date_from = activeFilters.date_from;
        if (activeFilters.date_to) params.date_to = activeFilters.date_to;
      } else {
        // Bound the silent query to what's actually on screen right now — see
        // visibleDateBounds' comment for why we can't just drop the date filter.
        const bounds = visibleDateBounds(meetings);
        if (bounds.date_from) params.date_from = bounds.date_from;
        if (bounds.date_to) params.date_to = bounds.date_to;
      }
      if (activeFilters.advisor_id) params.advisor_id = activeFilters.advisor_id;
      if (activeFilters.school_id) params.school_id = activeFilters.school_id;
      params.academic_year = year;
      const res = await axios.get("/schools/meetings/all", { params });
      if (silent) {
        // See recentDateBounds — non-fatal, the main poll's result still applies without it.
        const recent = activeFilters.status
          ? await axios.get("/schools/meetings/all", { params: { ...params, status: undefined, ...recentDateBounds() } })
              .then(r => r.data || []).catch(() => [])
          : [];
        setMeetings(prev => mergeMeetingsSilently(mergeMeetingsSilently(prev, res.data || []), recent));
      } else {
        setMeetings(res.data || []);
      }
    } catch {
      if (!silent) setError("שגיאה בטעינת הפגישות — נסה לרענן");
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useMeetingsPolling(() => loadAllMeetings(filters, academicYear, { silent: true }), true, [filters, academicYear]);
  const aiSummaryEnabled = useAiSummaryEnabled();

  // Per-school advisor-access, needed so AdvisorCell can flag no-access users on this
  // cross-school table (unlike SchoolPage.jsx, which is scoped to one school and can compute
  // this locally). {school_id: {advisor_id: bool}}
  const [accessMatrix, setAccessMatrix] = useState({});
  const [advisorAccessModal, setAdvisorAccessModal] = useState(null); // {schoolId, advisorId, advisorName, meetingDate}
  useEffect(() => {
    const schoolIds = [...new Set(meetings.map(m => m.school_id).filter(Boolean))];
    const advisorIds = (users || []).map(u => u.id);
    if (!schoolIds.length || !advisorIds.length) return;
    axios.post("/schools/advisor-access-matrix", { school_ids: schoolIds, advisor_ids: advisorIds })
      .then(res => setAccessMatrix(res.data || {}))
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meetings, users]);
  function usersWithAccessFor(m) {
    const map = accessMatrix[m.school_id];
    if (!map) return users || [];
    return (users || []).filter(u => map[u.id] !== false);
  }
  function usersWithoutAccessFor(m) {
    const map = accessMatrix[m.school_id];
    if (!map) return [];
    return (users || []).filter(u => u.role === "advisor" && map[u.id] === false);
  }
  function handleRequestAdvisorAccess(advisorId, advisorName, meetingDate, meeting) {
    setAdvisorAccessModal({ schoolId: meeting?.school_id, advisorId, advisorName, meetingDate });
  }
  async function refreshAccessMatrixForSchool(schoolId) {
    const advisorIds = (users || []).map(u => u.id);
    if (!schoolId || !advisorIds.length) return;
    try {
      const res = await axios.post("/schools/advisor-access-matrix", { school_ids: [schoolId], advisor_ids: advisorIds });
      setAccessMatrix(prev => ({ ...prev, ...(res.data || {}) }));
    } catch {}
  }

  function handleYearChange(year) {
    setAcademicYear(year);
    const next = { ...filters, date_from: getAcademicYearStartDate(year) };
    setFilters(next);
    loadAllMeetings(next, year);
  }

  async function loadOrgSchools() {
    setLoadingSchools(true);
    try {
      // An advisor granted this tab ("הרשאות ניהול") sees every school of the org here.
      const res = await axios.get("/schools/", myRole === "advisor" ? { params: { scope: "admin" } } : undefined);
      setSchools(res.data || []);
    } catch {
      setSchools([]);
    } finally {
      setLoadingSchools(false);
      setSchoolsLoaded(true);
    }
  }

  // Persist all filter/search state to sessionStorage on every change
  useEffect(() => {
    saveState({ savedOn: todayLocal(), filters, showAdvanced, nameFilter, symbolFilter, cityFilter, districtFilter });
  }, [filters, showAdvanced, nameFilter, symbolFilter, cityFilter, districtFilter]);

  // The daily date-range reset also has to happen while the page stays open overnight (the
  // initial-state check above only runs on entry): checked every minute and whenever the tab
  // becomes visible / focused again.
  const datesDayRef = useRef(todayLocal());
  useEffect(() => {
    function resetDatesOnNewDay() {
      const today = todayLocal();
      if (datesDayRef.current === today) return;
      datesDayRef.current = today;
      const next = { ...filters, date_from: today, date_to: today };
      setFilters(next);
      loadAllMeetings(next, academicYear);
    }
    function onVisible() { if (document.visibilityState === "visible") resetDatesOnNewDay(); }
    const id = setInterval(resetDatesOnNewDay, 60_000);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", resetDatesOnNewDay);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", resetDatesOnNewDay);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, academicYear]);

  useEffect(() => {
    loadAllMeetings(filters);
    loadOrgSchools();
    if (!users || users.length === 0) loadUsers?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    axios.get("/calendar/connection")
      .then(r => setShowCalendarColumn(r.data?.org?.status === "connected"))
      .catch(() => {});
  }, []);

  function setServerFilter(key, val) {
    const next = { ...filters, [key]: val || null };
    setFilters(next);
    loadAllMeetings(next);
  }

  function clearFilters() {
    const reset = buildDefaultFilters();
    setFilters(reset);
    setNameFilter("");
    setSymbolFilter("");
    setCityFilter("");
    setDistrictFilter("");
    loadAllMeetings(reset);
  }

  const displayedMeetings = useMemo(() => {
    let result = meetings;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      result = result.filter(m =>
        (m.school_name || "").toLowerCase().includes(q) ||
        (m.school_symbol || "").toLowerCase().includes(q) ||
        (m.school_city || "").toLowerCase().includes(q) ||
        (m.advisor_profiles || []).some(p => (p.full_name || p.email || "").toLowerCase().includes(q))
      );
    }
    if (nameFilter.trim()) {
      const q = nameFilter.trim().toLowerCase();
      result = result.filter(m => (m.school_name || "").toLowerCase().includes(q));
    }
    if (symbolFilter.trim()) {
      result = result.filter(m => (m.school_symbol || "").toLowerCase().includes(symbolFilter.trim()));
    }
    if (cityFilter.trim()) {
      const q = cityFilter.trim().toLowerCase();
      result = result.filter(m => (m.school_city || "").toLowerCase().includes(q));
    }
    if (districtFilter.trim()) {
      const q = districtFilter.trim().toLowerCase();
      result = result.filter(m => (m.school_district || "").toLowerCase().includes(q));
    }
    return result;
  }, [meetings, search, nameFilter, symbolFilter, cityFilter, districtFilter]);

  // Non-canonical status values present in imported meetings the org chose to keep as free
  // text — added to the status filter dropdown so they're still filterable.
  const extraStatusOptions = useMemo(() => {
    const canon = new Set(MEETING_STATUS_OPTIONS.map(o => o.value));
    const seen = new Set();
    for (const m of meetings) {
      const s = (m.status || "").trim();
      if (s && !canon.has(s)) seen.add(s);
    }
    return [...seen].sort((a, b) => a.localeCompare(b, "he"));
  }, [meetings]);

  // Cheap client-side signal that there's imported free-text data worth offering to map —
  // any of the three label fields carrying a value that isn't one of the canonical options.
  const hasUnrecognizedImportValues = useMemo(() => {
    const canonStatus = new Set(MEETING_STATUS_OPTIONS.map(o => o.value));
    const canonType = new Set(MEETING_TYPE_OPTIONS.map(o => o.value));
    const canonSvc = new Set(MEETING_SERVICE_TYPE_OPTIONS.map(o => o.value));
    return meetings.some(m => {
      const s = (m.status || "").trim();
      const t = (m.meeting_type || "").trim();
      const v = (m.meeting_service_type || "").trim();
      return (s && !canonStatus.has(s)) || (t && !canonType.has(t)) || (v && !canonSvc.has(v));
    });
  }, [meetings]);

  function normalizeTime(t) {
    if (!t) return null;
    const digits = t.replace(/\D/g, "");
    if (!digits) return null;
    let hh, mm;
    if (digits.length <= 2) { hh = digits.padStart(2, "0"); mm = "00"; }
    else if (digits.length === 3) { hh = "0" + digits[0]; mm = digits.slice(1); }
    else { hh = digits.slice(0, 2); mm = digits.slice(2, 4); }
    if (parseInt(hh) > 23) hh = "23";
    if (parseInt(mm) > 59) mm = "59";
    return `${hh}:${mm}`;
  }

  async function updateMeeting(draft) {
    if (!draft?.id) return;
    setMeetings(prev => prev.map(m => m.id === draft.id ? { ...m, ...draft } : m));
    const payload = {
      meeting_date: draft.meeting_date || null,
      // Present only when the user changed it — see MeetingRow.performSave.
      ...(draft.status ? { status: draft.status, status_changed: true } : {}),
      start_time: normalizeTime(draft.start_time),
      end_time: normalizeTime(draft.end_time),
      // Present only when the user changed the advisors — see MeetingRow.performSave.
      ...("advisor_ids" in draft ? { advisor_ids: draft.advisor_ids || [] } : {}),
      participants: draft.participants || [],
      meeting_type: draft.meeting_type || null,
      meeting_service_type: draft.meeting_service_type || null,
      actual_duration: draft.actual_duration || null,
      notes: draft.notes || null,
      // reminder_enabled is intentionally NOT sent here — the toggle writes via its own
      // PATCH so a racing field autosave can't flip it back. See MeetingRow.patchReminder.
      primary_contact_key: draft.primary_contact_key || null,
      stage_scope: draft.stage_scope || null,
    };
    try {
      const res = await axios.put(`/schools/${draft.school_id}/meetings/${draft.id}`, payload, { headers: { "X-Client-Surface": "admin" } });
      const base = { ...res.data, school_name: draft.school_name, school_symbol: draft.school_symbol, school_city: draft.school_city, school_id: draft.school_id };
      // Names follow what the server holds — the advisors may not have been sent (unchanged
      // in this row) while someone else joined meanwhile.
      setMeetings(prev => prev.map(m => {
        if (m.id !== draft.id) return m;
        const known = [...(draft.advisor_profiles || []), ...(m.advisor_profiles || [])];
        const advisorProfiles = (res.data?.advisor_ids || []).map(id => known.find(p => p?.id === id)).filter(Boolean);
        return { ...base, advisor_profiles: advisorProfiles };
      }));
    } catch (err) {
      console.error("Update meeting failed:", err);
      loadAllMeetings(filters, academicYear, { silent: true });
      throw err; // let the row (MeetingRow.performSave) keep its draft and surface the failure
    }
  }

  // Rejects on failure — MeetingsTable shows why.
  async function deleteMeeting(meetingId, { confirmAll } = {}) {
    const m = meetings.find(x => x.id === meetingId);
    if (!m) return;
    await axios.delete(`/schools/${m.school_id}/meetings/${meetingId}`, { params: confirmAll ? { confirm_all: true } : {} });
    setMeetings(prev => prev.filter(x => x.id !== meetingId));
    setSelectedIds(prev => { const n = { ...prev }; delete n[meetingId]; return n; });
  }

  async function createMeetingRow(school, stageScope) {
    // Default advisor(s) now come from the school's per-service-type "יועץ מלווה" lists
    // (same convenience already used on the school card, SchoolPage.jsx) — resolved via the
    // meeting's default service type, which may pull in more than one advisor (gefen_current).
    let schoolServiceType = null;
    let yearData = null;
    try {
      const yad = await axios.get(`/schools/${school.id}/year-admin-data`, { params: { academic_year: academicYear } });
      yearData = yad.data || null;
      schoolServiceType = yad.data?.service_type || null;
    } catch {
      // non-fatal — meeting creation proceeds without a pre-filled service type
    }
    const meetingServiceType = defaultMeetingServiceType(schoolServiceType);
    const typed = typedAdvisorsFor({ school_id: school.id });
    const defaultAdvisorIds = resolveDefaultAdvisorIds(meetingServiceType, {
      gefenAdvisors: typed.gefen, currentAdvisors: typed.current, districtAdvisors: typed.district,
    });
    const defaultAdvisorProfiles = [typed.gefen, typed.current, typed.district]
      .flat().filter(p => defaultAdvisorIds.includes(p.id))
      .filter((p, i, arr) => arr.findIndex(x => x.id === p.id) === i);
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
    // The card's "משתתפים קבועים" of this type, when set, instead of the principal default.
    ({ participants } = withCardParticipants(school, yearData, meetingServiceType, stageScope, participants));
    const payload = {
      status: "scheduled", meeting_type: "remote",
      meeting_service_type: meetingServiceType,
      advisor_ids: defaultAdvisorIds,
      participants,
      primary_contact_key: defaultPrimaryContactKey(participants),
      academic_year: academicYear,
      ...(stageScope === "tichon" || stageScope === "chativa" || stageScope === "both" ? { stage_scope: stageScope } : {}),
    };
    try {
      const res = await axios.post(`/schools/${school.id}/meetings`, payload, { headers: { "X-Client-Surface": "admin" } });
      const newMeeting = {
        ...res.data,
        advisor_profiles: defaultAdvisorProfiles,
        school_name: school.name, school_symbol: school.symbol, school_city: school.city,
        school_client_type: school.client_type || "school",
      };
      setMeetings(prev => [newMeeting, ...prev]);
      sessionCreatedMeetingIdsRef.current.add(newMeeting.id);
    } catch (err) {
      console.error("Failed to create meeting:", err);
    }
  }

  // Books a meeting from an "איתור יועץ" search result — advisor/date/time are already fixed
  // by the chosen slot, unlike createMeetingRow which resolves a default advisor from the
  // school's own assigned-advisor lists. Two stages: first check the advisor actually has
  // access to this school (same proactive check DirectCoordinationModal does before sending —
  // schools_router.py's GET .../advisor-access), then create the meeting.
  async function createMeetingFromAdvisorFinder(advisorId, meetingDate, startTime, endTime, school, advisorFullName) {
    let hasAccess = true;
    try {
      const res = await axios.get(`/schools/${school.id}/advisor-access`, { params: { advisor_ids: advisorId } });
      hasAccess = res.data?.[advisorId] !== false;
    } catch {
      // non-fatal — same as DirectCoordinationModal.checkAdvisorAccess: a failed check
      // shouldn't block creating the meeting
    }
    if (!hasAccess) {
      setAdvisorAccessModal({
        schoolId: school.id, advisorId, advisorName: advisorFullName, meetingDate,
        resumeMeeting: { advisorId, meetingDate, startTime, endTime, school, advisorFullName },
      });
      return;
    }
    await doCreateMeetingFromAdvisorFinder({ advisorId, meetingDate, startTime, endTime, school, advisorFullName });
  }

  async function doCreateMeetingFromAdvisorFinder({ advisorId, meetingDate, startTime, endTime, school, advisorFullName }) {
    let schoolServiceType = null;
    let yearData = null;
    try {
      const yad = await axios.get(`/schools/${school.id}/year-admin-data`, { params: { academic_year: academicYear } });
      yearData = yad.data || null;
      schoolServiceType = yad.data?.service_type || null;
    } catch {
      // non-fatal — meeting creation proceeds without a pre-filled service type
    }
    const meetingServiceType = defaultMeetingServiceType(schoolServiceType);
    const contacts = buildSchoolContacts(school);
    const principal = contacts.find(c => c.key === "principal");
    const { participants } = withCardParticipants(school, yearData, meetingServiceType, null, principal ? [principal] : []);
    const payload = {
      status: "scheduled", meeting_type: "remote",
      meeting_service_type: meetingServiceType,
      meeting_date: meetingDate, start_time: startTime, end_time: endTime,
      advisor_ids: [advisorId],
      participants,
      primary_contact_key: defaultPrimaryContactKey(participants),
      academic_year: academicYear,
    };
    try {
      const res = await axios.post(`/schools/${school.id}/meetings`, payload, { headers: { "X-Client-Surface": "admin" } });
      const newMeeting = {
        ...res.data,
        advisor_profiles: [{ id: advisorId, full_name: advisorFullName }],
        school_name: school.name, school_symbol: school.symbol, school_city: school.city,
        school_client_type: school.client_type || "school",
      };
      setMeetings(prev => [newMeeting, ...prev]);
      sessionCreatedMeetingIdsRef.current.add(newMeeting.id);
    } catch (err) {
      console.error("Failed to create meeting from advisor finder:", err);
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? `קביעת הפגישה נכשלה: ${detail}` : "קביעת הפגישה נכשלה — נסה שוב");
    }
  }

  async function createMeetingForSchool(school) {
    if (school.stage === "sheshshnati") {
      setPendingScopeSchool(school);
      setSchoolPickerFor(null);
      return;
    }
    await createMeetingRow(school, null);
    setSchoolPickerFor(null);
  }

  async function handleStageScopeChoice(scope) {
    const school = pendingScopeSchool;
    setPendingScopeSchool(null);
    if (!school) return;
    if (scope === "separate") {
      await createMeetingRow(school, "tichon");
      await createMeetingRow(school, "chativa");
    } else {
      await createMeetingRow(school, scope);
    }
  }

  // Resolves the { gefen, current, district } advisor-profile lists for the school a given
  // meeting belongs to, from the already-loaded `schools` list (list_schools attaches these).
  function typedAdvisorsFor(meeting) {
    const school = schools.find(s => s.id === meeting.school_id);
    return {
      gefen: school?.advisors_gefen || [],
      current: school?.advisors_current || [],
      district: school?.advisors_district || [],
    };
  }

  async function reassignSchool(meetingId, school) {
    try {
      await axios.patch(`/schools/meetings/${meetingId}/reassign-school`, { new_school_id: school.id });
      // Server clears participants/primary_contact_key on reassignment (they belonged to
      // the old school's staff) — mirror that here so the row doesn't show stale contacts.
      setMeetings(prev => prev.map(m => m.id === meetingId
        ? { ...m, school_id: school.id, school_name: school.name, school_symbol: school.symbol, school_city: school.city, participants: [], primary_contact_key: null }
        : m));
    } catch (err) {
      console.error("Failed to reassign school:", err);
    }
    setSchoolPickerFor(null);
  }

  function toggleSelect(id) {
    setSelectedIds(prev => ({ ...prev, [id]: !prev[id] }));
  }
  // The header checkbox marks the rows the table shows (after its header filters), like its own state.
  function toggleSelectAll() {
    const allSelected = tableShownMeetings.length > 0 && tableShownMeetings.every(m => selectedIds[m.id]);
    if (allSelected) {
      setSelectedIds(prev => { const n = { ...prev }; tableShownMeetings.forEach(m => delete n[m.id]); return n; });
    } else {
      setSelectedIds(prev => { const n = { ...prev }; tableShownMeetings.forEach(m => { n[m.id] = true; }); return n; });
    }
  }
  // The table's header filters/sort live inside MeetingsTable; the export takes its rows from
  // there, and nothing while the table isn't shown (loading / error / no meetings).
  const tableShown = !loading && !(error && meetings.length === 0) && displayedMeetings.length > 0;
  // "סמן פגישות": the marked meetings the table shows. The count, the downloads, the reminder and
  // the delete all act on exactly these — a marked row later hidden by a filter is left alone.
  // Also only meetings still in the list: the table reports its rows right after it renders, so for
  // a moment after a filter change its copy can be the previous list.
  const markedShown = useMemo(() => {
    if (!tableShown) return [];
    const current = new Set(displayedMeetings.map(m => m.id));
    return tableShownMeetings.filter(m => selectedIds[m.id] && current.has(m.id));
  }, [tableShown, tableShownMeetings, displayedMeetings, selectedIds]);
  const exportMeetings = !tableShown ? [] : markedShown.length ? markedShown : tableShownMeetings;
  const selectedCount = markedShown.length;

  async function sendStatusReminder(meeting, force = false) {
    try {
      const res = await axios.post(
        `/schools/meetings/${meeting.id}/send-status-reminder?force=${force}`,
      );
      if (res.data.already_sent && !force) {
        setAlreadySentModal({ meeting, lastSentAt: res.data.last_sent_at, recipients: res.data.recipients });
        return;
      }
      const names = (res.data.recipients || []).map(r => r.full_name || r.email || "").filter(Boolean).join(", ");
      const dateStr = meeting.meeting_date ? formatMeetingDate(meeting.meeting_date) : "";
      const schoolName = meeting.school_name || "";
      addReminderToast(`נשלחה תזכורת ל-${names} עבור עדכון סטטוס פגישה עם ${schoolName} (${dateStr})`);
    } catch (e) {
      const detail = e.response?.data?.detail;
      addReminderToast(detail || "שגיאה בשליחת התזכורת");
    }
  }

  async function sendBulkStatusReminders() {
    const eligible = markedShown.filter(m =>
      m.status === "scheduled" &&
      m.meeting_date <= todayLocal() &&
      m.end_time &&
      new Date(`${m.meeting_date}T${m.end_time}:00`) <= new Date()
    );
    if (!eligible.length) {
      addReminderToast("אין פגישות מתאימות לשליחת תזכורת");
      return;
    }
    const results = await Promise.allSettled(eligible.map(m =>
      axios.post(`/schools/meetings/${m.id}/send-status-reminder?force=true`)
    ));
    const sent = results.filter(r => r.status === "fulfilled").length;
    addReminderToast(`נשלחו תזכורות ל-${sent} פגישות`);
  }


  const sharedSelectedCount = markedShown.filter(m => (m.advisor_ids || []).length > 1).length;

  async function bulkDelete() {
    const ids = markedShown.map(m => m.id);
    const results = await Promise.allSettled(ids.map(id => {
      const m = meetings.find(x => x.id === id);
      return m ? axios.delete(`/schools/${m.school_id}/meetings/${id}`, { params: { confirm_all: true } }) : Promise.reject();
    }));
    const okIds = ids.filter((_, i) => results[i].status === "fulfilled");
    setMeetings(prev => prev.filter(m => !okIds.includes(m.id)));
    setSelectedIds({});
    setBulkDeleteConfirm(false);
    if (okIds.length < ids.length) {
      setError(`נמחקו ${okIds.length} מתוך ${ids.length} פגישות`);
    }
  }

  async function bulkReassignAdvisor(advisorId) {
    const advisor = (users || []).find(u => u.id === advisorId);
    const ids = Object.keys(selectedIds).filter(id => selectedIds[id]);
    await Promise.allSettled(ids.map(id => {
      const m = meetings.find(x => x.id === id);
      if (!m) return Promise.reject();
      const { status: _unchangedStatus, ...withoutStatus } = m;
      return updateMeeting({ ...withoutStatus, advisor_ids: [advisorId], advisor_profiles: advisor ? [advisor] : [] });
    }));
    setSelectedIds({});
  }


  const advancedFilterCount = (cityFilter ? 1 : 0) + (districtFilter ? 1 : 0);
  const currentSchoolPickerMeeting = schoolPickerFor && schoolPickerFor !== "new"
    ? meetings.find(m => m.id === schoolPickerFor)
    : null;
  const advisors = (users || []).filter(u => u.role === "advisor" || u.role === "manager" || u.role === "owner");

  // Several base filters carry non-obvious "hidden" defaults (status defaults to "נקבעה" not
  // "הכל"; the date range defaults to today, not empty) — a user can easily leave one of these set
  // without realizing the list is filtered. Each field highlights (blue label+dot+ring) the
  // moment its value diverges from that default, so the active filter is always visible at a
  // glance without needing to open/inspect the field.
  const activeBaseFilters = {
    date_from: (filters.date_from || "") !== todayLocal(),
    date_to: (filters.date_to || "") !== todayLocal(),
    status: (filters.status || "") !== "scheduled",
    advisor_id: !!filters.advisor_id,
    school_name: !!nameFilter,
    school_symbol: !!symbolFilter,
  };
  const activeBaseFilterCount = Object.values(activeBaseFilters).filter(Boolean).length;
  const totalActiveFilterCount = activeBaseFilterCount + advancedFilterCount;

  return (
    <div>
      {/* Status reminder toasts */}
      {reminderToasts.length > 0 && (
        <div className="fixed bottom-4 left-4 z-50 flex flex-col gap-2 items-start" dir="rtl">
          {reminderToasts.map(t => (
            <div key={t.id} role="alert"
              className="flex items-start gap-3 bg-white border border-sky-200 rounded-xl shadow-lg px-4 py-3 w-80 max-w-[calc(100vw-2rem)]">
              <span className="text-xl mt-0.5 flex-shrink-0" aria-hidden="true">🔔</span>
              <p className="text-sm text-slate-800 leading-snug flex-1">{t.msg}</p>
              <button aria-label="סגור" onClick={() => setReminderToasts(prev => prev.filter(x => x.id !== t.id))}
                className="text-slate-400 hover:text-slate-600 flex-shrink-0 mt-0.5 p-0.5 rounded">
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" fill="currentColor">
                  <path d="M10.5 1.5L1.5 10.5M1.5 1.5L10.5 10.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/>
                </svg>
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Already-sent confirmation modal */}
      {alreadySentModal && (() => {
        const { meeting, lastSentAt, recipients } = alreadySentModal;
        const d = new Date(lastSentAt);
        const pad = n => String(n).padStart(2, "0");
        const dateStr = `${pad(d.getDate())}.${pad(d.getMonth()+1)}.${String(d.getFullYear()).slice(-2)}`;
        const timeStr = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
        const names = (recipients || []).map(r => r.full_name || r.email || "").filter(Boolean).join(", ");
        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-sm" dir="rtl">
            <div className="bg-white rounded-2xl shadow-2xl p-6 w-[360px] flex flex-col gap-4">
              <h2 className="text-base font-bold text-slate-800 text-center">תזכורת כבר נשלחה</h2>
              <p className="text-sm text-slate-600 text-center leading-relaxed">
                תזכורת כבר נשלחה ב-<strong>{dateStr}</strong> בשעה <strong>{timeStr}</strong>
                {names ? <> ל-<strong>{names}</strong></> : ""}.
                <br />האם לשלוח תזכורת חדשה בכל זאת?
              </p>
              <div className="flex gap-3 justify-center mt-1">
                <button type="button"
                  onClick={() => { sendStatusReminder(meeting, true); setAlreadySentModal(null); }}
                  className="px-5 py-2 rounded-full bg-sky-600 hover:bg-sky-700 text-white text-sm font-semibold transition-colors">
                  שלח תזכורת חדשה
                </button>
                <button type="button" onClick={() => setAlreadySentModal(null)}
                  className="px-5 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold transition-colors">
                  ביטול
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {summaryModalFor && (
        <MeetingSummaryModal
          meeting={summaryModalFor}
          onClose={() => setSummaryModalFor(null)}
          onOpenNotes={openMeetingNotesFor}
          onUploadStarted={meetingId => setMeetings(prev => prev.map(m => m.id === meetingId ? { ...m, summary_status: "processing" } : m))}
        />
      )}

      {schoolPickerFor === "new" && (
        <SchoolPickerModal schools={schools} onConfirm={createMeetingForSchool} onCancel={() => setSchoolPickerFor(null)} includeClientEntities />
      )}

      {pendingScopeSchool && (
        <StageScopeModal schoolName={pendingScopeSchool.name}
          onChoose={handleStageScopeChoice}
          onCancel={() => setPendingScopeSchool(null)} />
      )}

      {schoolPickerFor === "direct" && (
        <SchoolPickerModal schools={schools}
          onConfirm={school => { setDirectCoordSchool(school); setSchoolPickerFor(null); }}
          onCancel={() => setSchoolPickerFor(null)} />
      )}

      {directCoordSchool && (
        <DirectCoordinationModal school={directCoordSchool} advisors={advisors} allowPermanentAccess={myRole !== "advisor"}
          onClose={() => setDirectCoordSchool(null)}
          onSent={() => {}} />
      )}

      {advisorAccessModal && (
        <AdvisorAccessGrantModal
          schoolId={advisorAccessModal.schoolId}
          advisorId={advisorAccessModal.advisorId}
          advisorName={advisorAccessModal.advisorName}
          allowPermanent={myRole !== "advisor"}
          mode={{ type: "single_date", meetingDate: advisorAccessModal.meetingDate || new Date().toISOString().slice(0, 10) }}
          onGranted={() => {
            const { schoolId: sid, resumeMeeting } = advisorAccessModal;
            setAdvisorAccessModal(null);
            if (resumeMeeting) {
              doCreateMeetingFromAdvisorFinder(resumeMeeting);
            } else {
              refreshAccessMatrixForSchool(sid);
            }
          }}
          onCancel={() => setAdvisorAccessModal(null)}
        />
      )}

      {automationsModalOpen && (
        <MeetingAutomationsModal onClose={() => setAutomationsModalOpen(false)} />
      )}

      {blockedDatesOpen && (
        <BlockedDatesModal schools={schools} onClose={() => setBlockedDatesOpen(false)} />
      )}

      {importMeetingsOpen && (
        <ImportMeetingsModal
          orgUsers={users}
          academicYear={academicYear}
          onClose={() => setImportMeetingsOpen(false)}
          onImported={() => loadAllMeetings(filters)}
        />
      )}

      {valueMappingOpen && (
        <ImportValueMappingModal
          onClose={() => setValueMappingOpen(false)}
          onDone={() => loadAllMeetings(filters)}
        />
      )}

      {advisorFinderOpen && (
        <AdvisorFinderModal schools={schools} users={users} onClose={() => setAdvisorFinderOpen(false)}
          canEditSettings={myRole === "owner" || myRole === "manager"}
          onBook={createMeetingFromAdvisorFinder} />
      )}

      {bulkDeleteConfirm && (
        <DeleteMeetingModal
          titleText="מחיקת פגישות"
          confirmText={`האם למחוק ${selectedCount} פגישות לצמיתות? לא ניתן לשחזר פעולה זו.${sharedSelectedCount ? ` שימו לב: ב-${sharedSelectedCount} מהן יש יותר מיועץ מבצע אחד, והן יימחקו אצל כל היועצים.` : ""}`}
          onConfirm={bulkDelete}
          onCancel={() => setBulkDeleteConfirm(false)}
        />
      )}

      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-3">
          <h1 className="text-xl font-bold text-slate-900">פגישות</h1>
          <AcademicYearSelector value={academicYear} onChange={handleYearChange} />
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <button type="button" onClick={() => setSchoolPickerFor("new")}
              className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
              <span aria-hidden="true">+</span> הוסף פגישה
            </button>
          </div>
          {manageOthers && (
          <div className="relative">
            <button type="button" onClick={() => setSchoolPickerFor("direct")}
              className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
              <span aria-hidden="true">🔗</span> תיאום עצמי
            </button>
          </div>
          )}
          {showAdvisorFinderButton && (
            <div className="relative">
              <button type="button" onClick={() => setAdvisorFinderOpen(true)}
                className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
                <span aria-hidden="true">🔎</span> איתור יועץ
              </button>
            </div>
          )}
          {showAutomationsButton && (
            <div className="relative">
              <button type="button" onClick={() => setAutomationsModalOpen(true)}
                className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
                <span aria-hidden="true">⚙️</span> אוטומציות
              </button>
            </div>
          )}
          {showImportMeetingsButton && (
            <div className="relative">
              <button type="button" onClick={() => setImportMeetingsOpen(true)}
                className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
                <span aria-hidden="true">📥</span> ייבא פגישות
              </button>
            </div>
          )}
          {showImportMeetingsButton && hasUnrecognizedImportValues && (
            <div className="relative">
              <button type="button" onClick={() => setValueMappingOpen(true)}
                className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium text-amber-700">
                <span aria-hidden="true">🏷️</span> מיפוי ערכים מיובאים
              </button>
            </div>
          )}
          {showAutomationsButton && (
            <div className="relative">
              <button type="button" onClick={() => setBlockedDatesOpen(true)}
                className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium">
                <span aria-hidden="true">🚫</span> תאריכים חסומים
              </button>
            </div>
          )}
          <button type="button" onClick={() => setShowAdvanced(o => !o)} aria-expanded={showAdvanced}
            className={`flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl transition-all font-medium ${showAdvanced || advancedFilterCount > 0 ? "btn-blue" : "btn-ghost"}`}>
            <svg aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
              <polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>
            </svg>
            סינון מתקדם
            {advancedFilterCount > 0 && (
              <span className="inline-flex items-center justify-center w-4 h-4 text-xs font-bold rounded-full bg-white/80 text-blue-700 leading-none">
                {advancedFilterCount}
              </span>
            )}
          </button>
        </div>
      </div>

      {/* Always-visible base filter panel */}
      <div className="glass-card rounded-xl p-4 mb-3 relative" dir="rtl">
        {/* Filter fields + נקה סינון in the same flex row */}
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <FilterLabel htmlFor="filter-date-from" active={activeBaseFilters.date_from}>מתאריך</FilterLabel>
            <DateField id="filter-date-from" value={filters.date_from || ""}
              onChange={v => setServerFilter("date_from", v)}
              className={INPUT_CLS + (activeBaseFilters.date_from ? ACTIVE_INPUT_CLS : "")} />
          </div>
          <div>
            <FilterLabel htmlFor="filter-date-to" active={activeBaseFilters.date_to}>עד תאריך</FilterLabel>
            <DateField id="filter-date-to" value={filters.date_to || ""}
              onChange={v => setServerFilter("date_to", v)}
              className={INPUT_CLS + (activeBaseFilters.date_to ? ACTIVE_INPUT_CLS : "")} />
          </div>
          <div>
            <FilterLabel htmlFor="filter-status" active={activeBaseFilters.status}>סטטוס</FilterLabel>
            <select id="filter-status" value={filters.status || ""} onChange={e => setServerFilter("status", e.target.value)}
              className={INPUT_CLS + (activeBaseFilters.status ? ACTIVE_INPUT_CLS : "")}>
              <option value="">הכל</option>
              {MEETING_STATUS_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
              {extraStatusOptions.length > 0 && (
                <optgroup label="ערכים מיובאים (טקסט חופשי)">
                  {extraStatusOptions.map(v => <option key={v} value={v}>{v}</option>)}
                </optgroup>
              )}
            </select>
          </div>
          <div>
            <FilterLabel htmlFor="filter-advisor" active={activeBaseFilters.advisor_id}>יועץ מבצע</FilterLabel>
            <select id="filter-advisor" value={filters.advisor_id || ""} onChange={e => setServerFilter("advisor_id", e.target.value)}
              className={INPUT_CLS + (activeBaseFilters.advisor_id ? ACTIVE_INPUT_CLS : "")}>
              <option value="">הכל</option>
              {advisors.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
            </select>
          </div>
          <div>
            <FilterLabel htmlFor="filter-school-name" active={activeBaseFilters.school_name}>שם מוסד</FilterLabel>
            <input id="filter-school-name" type="text" value={nameFilter}
              onChange={e => setNameFilter(e.target.value)}
              placeholder="חיפוש לפי שם..."
              className={INPUT_CLS + (activeBaseFilters.school_name ? ACTIVE_INPUT_CLS : "")} />
          </div>
          <div>
            <FilterLabel htmlFor="filter-school-symbol" active={activeBaseFilters.school_symbol}>סמל מוסד</FilterLabel>
            <input id="filter-school-symbol" type="text" value={symbolFilter}
              onChange={e => setSymbolFilter(e.target.value)}
              placeholder="סמל..."
              className={INPUT_CLS + " w-28" + (activeBaseFilters.school_symbol ? ACTIVE_INPUT_CLS : "")} />
          </div>
          <button type="button" onClick={clearFilters}
            className={`flex items-center gap-1 text-xs transition-colors px-1 py-1.5 self-end ${totalActiveFilterCount > 0 ? "text-blue-600 font-medium hover:text-blue-700" : "text-slate-400 hover:text-slate-600"}`}>
            נקה סינון
            {totalActiveFilterCount > 0 && (
              <span aria-hidden="true" className="inline-flex items-center justify-center w-4 h-4 text-[10px] font-bold rounded-full bg-blue-100 text-blue-700 leading-none">
                {totalActiveFilterCount}
              </span>
            )}
          </button>
          <MeetingsExportButtons
            className="ms-auto self-start"
            meetings={exportMeetings}
            buildTable={buildSchoolMeetingsTable}
            title={`${markedShown.length ? "פגישות נבחרות" : "פגישות"} (${exportMeetings.length})`}
            fileName={markedShown.length ? "פגישות_נבחרות" : "פגישות"}
            selection={{
              active: selectable, count: selectedCount,
              onStart: () => { setSelectable(true); setSelectedIds({}); },
              onStop: () => { setSelectedIds({}); setSelectable(false); },
            }}
            leadingActions={manageOthers &&
              <button type="button" onClick={sendBulkStatusReminders}
                className="text-xs px-3 py-1.5 rounded-xl font-semibold text-white transition-colors"
                style={{ background: "#0284c7" }}>
                שלח תזכורת לעדכון סטטוס
              </button>
            }
            trailingActions={canDeleteMeetings && manageOthers && (
              <button type="button" onClick={() => setBulkDeleteConfirm(true)}
                className="text-xs px-3 py-1.5 rounded-xl font-semibold text-white transition-colors"
                style={{ background: "#dc2626" }}>
                מחק
              </button>
            )}
          />
        </div>
      </div>

      {/* Advanced filter panel */}
      {showAdvanced && (
        <div className="glass-card rounded-xl p-4 mb-3 flex flex-wrap items-end gap-4" dir="rtl">
          <div>
            <FilterLabel htmlFor="filter-city" active={!!cityFilter}>עיר</FilterLabel>
            <input id="filter-city" type="text" value={cityFilter}
              onChange={e => setCityFilter(e.target.value)}
              placeholder="חיפוש לפי עיר..."
              className={INPUT_CLS + (cityFilter ? ACTIVE_INPUT_CLS : "")} />
          </div>
          <div>
            <FilterLabel htmlFor="filter-district" active={!!districtFilter}>מחוז</FilterLabel>
            <input id="filter-district" type="text" value={districtFilter}
              onChange={e => setDistrictFilter(e.target.value)}
              placeholder="חיפוש לפי מחוז..."
              className={INPUT_CLS + (districtFilter ? ACTIVE_INPUT_CLS : "")} />
          </div>
        </div>
      )}

      {loading ? (
        <div className="glass-card rounded-2xl p-10 flex justify-center">
          <div role="status" aria-label="טוען פגישות"><div aria-hidden="true" className="spinner w-8 h-8" /></div>
        </div>
      ) : error && meetings.length === 0 ? (
        <div role="alert" className="glass-card rounded-2xl p-6 text-center">
          <p className="text-red-600 mb-3">{error}</p>
          <button onClick={() => loadAllMeetings(filters)} className="btn-blue text-sm px-4 py-2">רענן</button>
        </div>
      ) : displayedMeetings.length === 0 ? (
        <div className="glass-card rounded-2xl p-12 text-center">
          <p className="text-3xl mb-3">📅</p>
          <p className="font-semibold text-slate-700 mb-1">אין פגישות להצגה</p>
          <p className="text-slate-400 text-sm mb-4">נסה לשנות את הסינון או להוסיף פגישה חדשה</p>
        </div>
      ) : (
        <div className="relative">
          {error && <p role="alert" className="text-red-600 text-sm mb-2">{error}</p>}
          <MeetingsTable
            clientSurface="admin"
            onDisplayedMeetingsChange={setTableShownMeetings}
            meetings={displayedMeetings}
            usersWithAccessFor={usersWithAccessFor}
            usersWithoutAccessFor={usersWithoutAccessFor}
            contactsFor={m => {
              // null = contacts unknown (school list still loading / not in the list), so
              // the participants cell doesn't flag every saved participant as changed.
              const s = schools.find(s => s.id === m.school_id);
              return s ? buildSchoolContacts(s) : null;
            }}
            schoolStageFor={m => schools.find(s => s.id === m.school_id)?.stage}
            onSave={updateMeeting}
            onMeetingPatched={(id, patch) => setMeetings(prev => prev.map(m => m.id === id ? { ...m, ...patch } : m))}
            onDelete={deleteMeeting}
            // The table acts as a manager's for an advisor allowed to manage other advisors'
            // meetings, and as an advisor's (other advisors' rows read-only) otherwise. The
            // server enforces the same rule (schools_router._manages_others_meetings).
            currentUserRole={myRole === "advisor" && manageOthers ? "manager" : myRole}
            currentUserId={myUserId}
            onMeetingMovedYear={meetingId => {
              setMeetings(prev => prev.filter(x => x.id !== meetingId));
              setSelectedIds(prev => { const n = { ...prev }; delete n[meetingId]; return n; });
            }}
            onOpenNotes={openMeetingNotesFor}
            onRequestAccess={handleRequestAdvisorAccess}
            canDeleteMeetings={canDeleteMeetings}
            showSchoolColumn
            schoolLabelFor={meetingSchoolLabel}
            onOpenSchoolPicker={id => setSchoolPickerFor(id)}
            selectable={selectable}
            selectedIds={selectedIds}
            onToggleSelect={toggleSelect}
            onToggleSelectAll={toggleSelectAll}
            onSendStatusReminder={manageOthers ? sendStatusReminder : undefined}
            showCalendarColumn={showCalendarColumn}
            onOpenSummary={setSummaryModalFor}
            aiSummaryEnabled={aiSummaryEnabled}
            typedAdvisorsFor={typedAdvisorsFor}
          />
          {currentSchoolPickerMeeting && (
            <SchoolPickerPopover
              schools={schools}
              currentSchoolId={currentSchoolPickerMeeting.school_id}
              onConfirm={s => reassignSchool(currentSchoolPickerMeeting.id, s)}
              onClose={() => setSchoolPickerFor(null)}
            />
          )}
        </div>
      )}

    </div>
  );
});

export default AdminMeetingsTab;
