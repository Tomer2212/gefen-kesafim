import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import axios from "axios";
import { History, Phone, PhoneCall, UsersRound, CalendarDays } from "lucide-react";
import { CallsTable } from "../components/calls/CallsTable";
import Sidebar from "../components/Sidebar";
import { AcademicYearSelector } from "../components/AcademicYearSelector";
import { MultiSelectChips } from "../components/MultiSelectChips";
import { SchoolActivityModal } from "../components/SchoolActivityModal";
import SchoolEmailButton from "../components/meetings/SchoolEmailButton";
import { MeetingsTable } from "../components/meetings/MeetingsTable";
import { MeetingSummaryModal } from "../components/meetings/MeetingSummaryModal";
import MeetingsExportButtons from "../components/meetings/MeetingsExportButtons";
import { entityMeetingsTable, safeExportName } from "../components/meetings/meetingsExport";
import { buildSchoolContacts } from "../components/meetings/schoolContacts";
import { mergeMeetingsSilently } from "../components/meetings/mergeMeetings";
import { useMeetingsPolling } from "../hooks/useMeetingsPolling";
import { useAiSummaryEnabled } from "../hooks/useAiSummaryEnabled";
import { useMeetingNotes } from "../context/MeetingNotesContext";
import { DEFAULT_ACADEMIC_YEAR } from "../constants/academicYears";
import { ENTITY_TYPE_LABELS } from "../constants/clientEntities";
import { DuplicateContactPhonesModal } from "../components/DuplicateContactPhonesModal";
import { ContactChangeMeetingsModal, previewContactChange, applyContactChangeDecisions } from "../components/meetings/ContactChangeMeetingsModal";
import { duplicatePhonesToConfirm, duplicatePhonesKey } from "../components/contactPhoneDuplicates";

// District / ownership client card ("/client/:clientId") — a lighter card than the school's:
// details (name, "לקוח של הארגון", contacts) and a meetings tab for logging work on the whole
// district / ownership in one row. The row is a `schools` row (client_type district/ownership),
// so meetings use the regular /schools/{id}/meetings endpoints. See backend/client_entities.py.

const WEEKDAY_OPTIONS = [
  { value: "sun", label: "א" },
  { value: "mon", label: "ב" },
  { value: "tue", label: "ג" },
  { value: "wed", label: "ד" },
  { value: "thu", label: "ה" },
  { value: "fri", label: "ו" },
];

const EMPTY_CONTACT = { role: "", name: "", phone: "", email: "", day_off: [] };
const TAB_IDS = ["info", "meetings", "calls"];

// Same rule as the server (clients_router.ContactIn): 9-10 digits starting with 0 (mobile or landline).
// A contact saved from a call (UnknownCallPopup) may hold the provider's form ("972524399715",
// "+972-52-..."): show it as a local number so editing doesn't flag a number the user never typed.
function normalizePhone(phone) {
  const digits = String(phone || "").replace(/\D/g, "");
  return digits.startsWith("972") && digits.length >= 11 ? `0${digits.slice(3)}` : digits;
}

function phoneError(phone) {
  return phone && !/^0\d{8,9}$/.test(phone) ? "9 או 10 ספרות, חייב להתחיל ב-0" : "";
}
const SURFACE_HEADERS = { headers: { "X-Client-Surface": "client_card" } };
const sectionCardCls = "bg-white rounded-2xl border border-slate-200/60 shadow-sm overflow-hidden";
const inputCls = "w-full text-sm border border-slate-200 rounded-lg px-2 py-1.5 outline-none focus:border-blue-400 bg-white";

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

function ContactsSection({ client, onSaved, onMeetingsChanged, canEditDirectly, canRequestUpdate, canEmail }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  // The contacts were saved but the meeting participants weren't updated.
  const [savedWarning, setSavedWarning] = useState("");
  // One phone number on several contacts — asked once per set of repeats ("שמור בכל זאת").
  const [phoneDupPrompt, setPhoneDupPrompt] = useState(null);
  const phoneDupConfirmedRef = useRef(null);
  // Asked before saving: future meetings still inviting a contact whose email this save takes off the card.
  const [contactChangeMeetings, setContactChangeMeetings] = useState(null);
  const contacts = client.extra_contacts || [];
  const canEdit = canEditDirectly || canRequestUpdate;

  function startEdit() {
    setDraft(contacts.length
      ? contacts.map(c => ({ ...EMPTY_CONTACT, ...c, phone: normalizePhone(c.phone), day_off: c.day_off || [] }))
      : [{ ...EMPTY_CONTACT }]);
    setError("");
    setNotice("");
    setSavedWarning("");
    setEditing(true);
  }

  function setField(i, field, value) {
    setDraft(prev => prev.map((c, j) => (j === i ? { ...c, [field]: value } : c)));
  }

  async function save(contactDecisions = null) {
    const cleaned = draft
      .map(c => ({ ...c, role: c.role.trim(), name: c.name.trim(), phone: c.phone.trim(), email: c.email.trim() }))
      .filter(c => c.name || c.phone || c.email);
    if (cleaned.some(c => phoneError(c.phone))) {
      setError("יש מספרי טלפון לא תקינים — יש לתקן את השדות המסומנים");
      return;
    }
    const phoneDupes = duplicatePhonesToConfirm({ extra_contacts: contacts }, { extra_contacts: cleaned });
    if (phoneDupes.length && phoneDupConfirmedRef.current !== duplicatePhonesKey(phoneDupes)) {
      setPhoneDupPrompt(phoneDupes);
      return;
    }
    // A contact's email leaves the card while they're still invited to a future meeting → ask first.
    if (canEditDirectly && !contactDecisions) {
      const affected = await previewContactChange(client.id, { extra_contacts: cleaned });
      if (affected.length) {
        setContactChangeMeetings(affected);
        return;
      }
    }
    setSaving(true);
    setError("");
    try {
      if (canEditDirectly) {
        const res = await axios.put(`/clients/${client.id}/contacts`, { extra_contacts: cleaned });
        onSaved(res.data);
        const decisionsError = await applyContactChangeDecisions(client.id, contactDecisions);
        setSavedWarning(decisionsError);
        if (!decisionsError && contactDecisions?.length) onMeetingsChanged?.();
      } else {
        await axios.post(`/schools/${client.id}/update-requests`, { proposed_changes: { extra_contacts: cleaned } });
        setNotice("הבקשה נשלחה לאישור מנהל");
      }
      setEditing(false);
    } catch (e) {
      setError(e?.response?.data?.detail || "השמירה נכשלה — נסה שוב");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className={sectionCardCls} aria-labelledby="client-contacts-title">
      <div className="flex items-center justify-between px-5 py-3 border-b border-slate-100">
        <h2 id="client-contacts-title" className="font-semibold text-slate-800 flex items-center gap-2">
          <Phone className="w-4 h-4 text-slate-400" aria-hidden="true" />
          אנשי קשר
        </h2>
        <div className="flex items-center gap-1">
          {canEmail && <SchoolEmailButton schoolId={client.id} schoolName={client.label} surface="client_card" />}
          {!editing && canEdit && (
            <button type="button" onClick={startEdit} className="btn-ghost text-sm px-3 py-1.5">
              {canEditDirectly ? "עריכה" : "בקשת עדכון"}
            </button>
          )}
        </div>
      </div>
      {notice && <p role="status" className="px-5 pt-3 text-sm text-green-700">{notice}</p>}
      {savedWarning && <p role="alert" className="px-5 pt-3 text-sm text-red-600">{savedWarning}</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-100 bg-slate-50/60 text-slate-500 text-xs">
              <th scope="col" className="text-right font-semibold py-2 px-3">תפקיד</th>
              <th scope="col" className="text-right font-semibold py-2 px-3">שם</th>
              <th scope="col" className="text-right font-semibold py-2 px-3">טלפון</th>
              <th scope="col" className="text-right font-semibold py-2 px-3">מייל</th>
              <th scope="col" className="text-right font-semibold py-2 px-3">יום חופשי</th>
              {editing && <th scope="col" className="py-2 px-3"><span className="sr-only">פעולות</span></th>}
            </tr>
          </thead>
          <tbody>
            {editing ? draft.map((c, i) => (
              <tr key={i} className="border-b border-slate-100">
                <td className="py-2 px-3">
                  <label htmlFor={`cc-role-${i}`} className="sr-only">תפקיד</label>
                  <input id={`cc-role-${i}`} className={inputCls} value={c.role} onChange={e => setField(i, "role", e.target.value)} placeholder="לדוגמה: מפקח/ת" />
                </td>
                <td className="py-2 px-3">
                  <label htmlFor={`cc-name-${i}`} className="sr-only">שם</label>
                  <input id={`cc-name-${i}`} className={inputCls} value={c.name} onChange={e => setField(i, "name", e.target.value)} />
                </td>
                <td className="py-2 px-3">
                  <label htmlFor={`cc-phone-${i}`} className="sr-only">טלפון</label>
                  <input id={`cc-phone-${i}`} inputMode="numeric" dir="ltr"
                    className={`${inputCls} text-center${phoneError(c.phone) ? " border-red-400 focus:border-red-500" : ""}`}
                    aria-invalid={!!phoneError(c.phone) || undefined}
                    aria-describedby={phoneError(c.phone) ? `cc-phone-err-${i}` : undefined}
                    value={c.phone} onChange={e => setField(i, "phone", e.target.value.replace(/\D/g, "").slice(0, 10))} />
                  {phoneError(c.phone) && (
                    <span id={`cc-phone-err-${i}`} role="alert" className="text-xs text-red-500 block mt-0.5">{phoneError(c.phone)}</span>
                  )}
                </td>
                <td className="py-2 px-3">
                  <label htmlFor={`cc-email-${i}`} className="sr-only">מייל</label>
                  <input id={`cc-email-${i}`} type="email" className={`${inputCls} text-center`} dir="ltr" value={c.email} onChange={e => setField(i, "email", e.target.value)} />
                </td>
                <td className="py-2 px-3">
                  <MultiSelectChips compact options={WEEKDAY_OPTIONS} selected={c.day_off || []} onChange={v => setField(i, "day_off", v)} />
                </td>
                <td className="py-2 px-3 text-center">
                  <button type="button" onClick={() => setDraft(prev => prev.filter((_, j) => j !== i))}
                    className="text-slate-400 hover:text-red-500 px-1" aria-label={`הסר איש קשר ${c.name || i + 1}`}>✕</button>
                </td>
              </tr>
            )) : contacts.length === 0 ? (
              <tr><td colSpan={5} className="py-6 text-center text-slate-400">אין אנשי קשר עדיין</td></tr>
            ) : contacts.map((c, i) => (
              <tr key={i} className="border-b border-slate-100 last:border-0">
                <td className="py-2.5 px-3 text-slate-600">{c.role || "—"}</td>
                <td className="py-2.5 px-3 font-medium text-slate-800">{c.name || "—"}</td>
                <td className="py-2.5 px-3 text-slate-600" dir="ltr">{c.phone || "—"}</td>
                <td className="py-2.5 px-3 text-slate-600" dir="ltr">{c.email || "—"}</td>
                <td className="py-2.5 px-3">
                  <div className="flex flex-wrap gap-1">
                    {(c.day_off || []).length === 0 ? <span className="text-slate-400">—</span> : c.day_off.map(v => (
                      <span key={v} className="text-xs font-medium px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 border border-slate-200">
                        {WEEKDAY_OPTIONS.find(o => o.value === v)?.label || v}
                      </span>
                    ))}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {editing && (
        <div className="flex flex-wrap items-center gap-2 px-5 py-3 border-t border-slate-100">
          <button type="button" onClick={() => setDraft(prev => [...prev, { ...EMPTY_CONTACT }])} className="btn-ghost text-sm px-3 py-1.5">
            + הוסף איש קשר
          </button>
          <div className="mr-auto flex items-center gap-2">
            {error && <span role="alert" className="text-sm text-red-600">{error}</span>}
            <button type="button" onClick={() => setEditing(false)} className="text-sm text-slate-500 hover:text-slate-700 px-3 py-1.5">ביטול</button>
            <button type="button" onClick={() => save()} disabled={saving} className="btn-blue text-sm px-4 py-1.5">
              {saving ? "שומר..." : canEditDirectly ? "שמירה" : "שלח בקשה"}
            </button>
          </div>
        </div>
      )}
      {phoneDupPrompt && (
        <DuplicateContactPhonesModal
          groups={phoneDupPrompt}
          onCancel={() => setPhoneDupPrompt(null)}
          onConfirm={() => {
            phoneDupConfirmedRef.current = duplicatePhonesKey(phoneDupPrompt);
            setPhoneDupPrompt(null);
            save();
          }}
        />
      )}
      {contactChangeMeetings && (
        <ContactChangeMeetingsModal
          items={contactChangeMeetings}
          onCancel={() => setContactChangeMeetings(null)}
          onConfirm={decisions => {
            setContactChangeMeetings(null);
            save(decisions);
          }}
        />
      )}
    </section>
  );
}

function ClientMarkSection({ client, onChanged, canMark, canRequestUpdate }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const labels = ENTITY_TYPE_LABELS[client.client_type];

  async function toggle() {
    const next = !client.is_client;
    setBusy(true);
    setMessage("");
    try {
      if (canMark) {
        const res = await axios.patch(`/clients/${client.id}/client-list`, { is_client: next });
        onChanged(res.data);
      } else {
        await axios.post(`/schools/${client.id}/update-requests`, { proposed_changes: { is_client: next } });
        setMessage("הבקשה נשלחה לאישור מנהל");
      }
    } catch (e) {
      setMessage(e?.response?.data?.detail || "הפעולה נכשלה — נסה שוב");
    } finally {
      setBusy(false);
    }
  }

  const canAct = canMark || canRequestUpdate;
  return (
    <section className={`${sectionCardCls} px-5 py-4 flex flex-wrap items-center gap-3`} aria-labelledby="client-mark-title">
      <UsersRound className="w-4 h-4 text-slate-400" aria-hidden="true" />
      <h2 id="client-mark-title" className="font-semibold text-slate-800">לקוח של הארגון</h2>
      {client.is_client
        ? <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-green-100 text-green-700">מסומן כלקוח</span>
        : <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-500">לא מסומן</span>}
      {canAct && (
        <button type="button" onClick={toggle} disabled={busy} className="btn-ghost text-sm px-3 py-1.5 mr-auto">
          {client.is_client
            ? (canMark ? "הסר סימון לקוח" : "בקש להסיר סימון לקוח")
            : (canMark ? `סמן את ה${labels.singular} כלקוח` : "בקש לסמן כלקוח")}
        </button>
      )}
      {message && <p role="status" className="w-full text-sm text-slate-600">{message}</p>}
    </section>
  );
}

export default function ClientPage() {
  const { clientId } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [client, setClient] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [activeTab, setActiveTab] = useState(() => (TAB_IDS.includes(searchParams.get("tab")) ? searchParams.get("tab") : "info"));
  const [academicYear, setAcademicYear] = useState(DEFAULT_ACADEMIC_YEAR);
  const [showActivity, setShowActivity] = useState(false);
  const [currentUser, setCurrentUser] = useState(null);
  const [users, setUsers] = useState([]);
  const [canDeleteMeetings, setCanDeleteMeetings] = useState(false);
  const [showCalendarColumn, setShowCalendarColumn] = useState(false);
  const [meetings, setMeetings] = useState([]);
  // What the table shows after its header filters/sort — what the export downloads.
  const [displayedMeetings, setDisplayedMeetings] = useState([]);
  // "סמן פגישות": with some marked, the downloads take only those (as in ניהול → פגישות).
  const [selectable, setSelectable] = useState(false);
  const [selectedIds, setSelectedIds] = useState({});
  const toggleSelect = useCallback(id => setSelectedIds(prev => ({ ...prev, [id]: !prev[id] })), []);
  const toggleSelectAll = useCallback(() => {
    setSelectedIds(prev => {
      const all = displayedMeetings.length > 0 && displayedMeetings.every(m => prev[m.id]);
      const next = { ...prev };
      displayedMeetings.forEach(m => { if (all) delete next[m.id]; else next[m.id] = true; });
      return next;
    });
  }, [displayedMeetings]);
  const selectedShown = useMemo(() => displayedMeetings.filter(m => selectedIds[m.id]), [displayedMeetings, selectedIds]);
  const exportMeetings = selectedShown.length > 0 ? selectedShown : displayedMeetings;
  function stopSelecting() { setSelectable(false); setSelectedIds({}); }
  useEffect(() => { setSelectable(false); setSelectedIds({}); }, [clientId, academicYear]);
  const [meetingsLoading, setMeetingsLoading] = useState(false);
  const [meetingsError, setMeetingsError] = useState("");
  const [summaryModalFor, setSummaryModalFor] = useState(null);
  const [canRemoveCall, setCanRemoveCall] = useState(false);
  const [calls, setCalls] = useState([]);
  const [callsLoading, setCallsLoading] = useState(false);
  const [callsError, setCallsError] = useState("");
  const [callsEnabled, setCallsEnabled] = useState(true);
  const loadedYearRef = useRef(null);
  const aiSummaryEnabled = useAiSummaryEnabled();
  const { openMeetingNotes } = useMeetingNotes();

  useEffect(() => {
    let cancelled = false;
    setLoadError("");
    axios.get(`/clients/${clientId}`)
      .then(res => { if (!cancelled) setClient(res.data); })
      .catch(err => {
        if (cancelled) return;
        setLoadError(err?.response?.status === 404 ? "הכרטיס לא נמצא" : "שגיאה בטעינת הכרטיס — נסה לרענן");
      });
    return () => { cancelled = true; };
  }, [clientId]);

  useEffect(() => {
    axios.get("/schools/users/me").then(res => {
      setCurrentUser(res.data || null);
      setCanDeleteMeetings(!!res.data?.can_delete_own_meetings);
      setCanRemoveCall(!!res.data?.can_remove_call_from_school);
      if (res.data?.role === "owner" || res.data?.role === "manager") {
        axios.get("/schools/users/all").then(r => setUsers(Array.isArray(r.data) ? r.data : [])).catch(() => {});
      }
    }).catch(() => {});
    axios.get("/calendar/connection")
      .then(r => setShowCalendarColumn(r.data?.org?.status === "connected"))
      .catch(() => {});
  }, []);

  async function loadMeetings({ silent } = {}) {
    if (!silent) setMeetingsLoading(true);
    setMeetingsError("");
    try {
      const res = await axios.get(`/schools/${clientId}/meetings`, { params: { academic_year: academicYear } });
      const rows = (res.data || []).map(m => ({ ...m, school_client_type: client?.client_type }));
      setMeetings(prev => (silent ? mergeMeetingsSilently(prev, rows) : rows));
    } catch {
      if (!silent) setMeetingsError("שגיאה בטעינת הפגישות — נסה לרענן");
    } finally {
      if (!silent) setMeetingsLoading(false);
    }
  }

  useEffect(() => {
    if (activeTab !== "meetings" || !client) return;
    const key = `${clientId}|${academicYear}`;
    if (loadedYearRef.current === key) return;
    loadedYearRef.current = key;
    loadMeetings();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, client, clientId, academicYear]);

  useMeetingsPolling(() => loadMeetings({ silent: true }), activeTab === "meetings" && !!client, [clientId, academicYear]);

  // Calls with the card's contacts (matched by phone) + calls linked to it by hand — the same
  // endpoint as the school card's "שיחות" tab.
  async function loadCalls() {
    setCallsLoading(true);
    setCallsError("");
    try {
      const res = await axios.get(`/schools/${clientId}/calls`, { params: { academic_year: academicYear } });
      setCalls(res.data?.calls || []);
      setCallsEnabled(res.data?.calls_enabled !== false);
    } catch (e) {
      // A permission refusal says why (refreshing won't help); anything else is transient.
      const detail = e?.response?.data?.detail;
      // 429 = the calls provider is busy (says to wait a minute).
      setCallsError([403, 429].includes(e?.response?.status) && typeof detail === "string" ? detail : "שגיאה בטעינת השיחות — נסה לרענן");
      setCalls([]);
    } finally {
      setCallsLoading(false);
    }
  }

  useEffect(() => {
    if (activeTab === "calls" && client) loadCalls();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, client?.id, academicYear]);

  async function addMeeting() {
    const payload = {
      status: "scheduled",
      meeting_type: "remote",
      advisor_ids: currentUser?.id ? [currentUser.id] : [],
      participants: [],
      academic_year: academicYear,
    };
    try {
      const res = await axios.post(`/schools/${clientId}/meetings`, payload, SURFACE_HEADERS);
      const advisorProfiles = (res.data?.advisor_ids || [])
        .map(id => users.find(u => u.id === id) || (currentUser?.id === id ? currentUser : null))
        .filter(Boolean);
      setMeetings(prev => [{ ...res.data, school_client_type: client.client_type, advisor_profiles: advisorProfiles }, ...prev]);
    } catch (err) {
      console.error("Failed to create meeting:", err);
    }
  }

  async function updateMeeting(draft) {
    if (!draft?.id) return;
    setMeetings(prev => prev.map(m => (m.id === draft.id ? { ...m, ...draft } : m)));
    const payload = {
      meeting_date: draft.meeting_date || null,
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
      primary_contact_key: draft.primary_contact_key || null,
      stage_scope: null,
    };
    try {
      const res = await axios.put(`/schools/${clientId}/meetings/${draft.id}`, payload, SURFACE_HEADERS);
      const advisorProfiles = (res.data?.advisor_ids || [])
        .map(id => users.find(u => u.id === id) || (draft.advisor_profiles || []).find(p => p.id === id))
        .filter(Boolean);
      setMeetings(prev => prev.map(m => (m.id === draft.id
        ? { ...res.data, school_client_type: client.client_type, advisor_profiles: advisorProfiles } : m)));
    } catch (err) {
      loadMeetings({ silent: true });
      throw err;
    }
  }

  async function deleteMeeting(meetingId, { confirmAll } = {}) {
    await axios.delete(`/schools/${clientId}/meetings/${meetingId}`, { params: confirmAll ? { confirm_all: true } : {} });
    setMeetings(prev => prev.filter(m => m.id !== meetingId));
  }

  function openNotes(meeting) {
    openMeetingNotes({ meetingId: meeting.id, schoolId: clientId, schoolName: client?.label });
  }

  const labels = client ? ENTITY_TYPE_LABELS[client.client_type] : null;
  const tabs = labels ? [
    { id: "info", label: `פרטי ה${labels.singular}`, Icon: UsersRound },
    { id: "meetings", label: "פגישות", Icon: CalendarDays },
    { id: "calls", label: "שיחות", Icon: PhoneCall },
  ] : [];

  return (
    <div dir="rtl" className="bg-scene min-h-screen">
      <Sidebar dark />
      <div style={{ marginRight: "var(--sidebar-w, 240px)", transition: "margin-right 0.25s cubic-bezier(0.4,0,0.2,1)" }}>
        <div className={`${activeTab === "meetings" ? "max-w-none" : "max-w-[100rem]"} mx-auto px-6 py-8`}>
          <button type="button" onClick={() => navigate("/")} className="text-sm text-slate-500 hover:text-slate-700 mb-4">
            → חזרה למסך הבית
          </button>

          {loadError && (
            <div role="alert" className="glass-card rounded-2xl p-6 text-center text-red-600">{loadError}</div>
          )}

          {!client && !loadError && (
            <div role="status" aria-label="טוען כרטיס" className="flex justify-center py-20">
              <div aria-hidden="true" className="spinner w-10 h-10" />
            </div>
          )}

          {client && (
            <>
              <div className="mb-6">
                <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700">{labels.singular}</span>
                <h1 className="text-2xl font-bold text-slate-900 mt-2">{client.label}</h1>
              </div>

              <div className="flex flex-wrap items-end gap-3 border-b border-slate-200 mb-6">
                <div className="flex gap-1" role="tablist" aria-label={`לשוניות כרטיס ${labels.singular}`}>
                  {tabs.map(({ id, label, Icon }) => (
                    <button key={id} type="button" role="tab" aria-selected={activeTab === id}
                      onClick={() => setActiveTab(id)}
                      className={`flex items-center gap-1.5 px-4 py-2.5 text-sm font-medium border-b-2 -mb-px transition-colors ${
                        activeTab === id ? "border-blue-600 text-blue-700" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
                      <Icon className="w-4 h-4" aria-hidden="true" />
                      {label}
                    </button>
                  ))}
                </div>
                <div className="pb-1.5 mr-auto flex items-center gap-2">
                  {activeTab === "info" && (
                    <button type="button" onClick={() => setShowActivity(true)}
                      className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-700 px-2.5 py-1 rounded-lg hover:bg-slate-100">
                      <History className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                      תיעוד פעולות
                    </button>
                  )}
                  <AcademicYearSelector value={academicYear} onChange={setAcademicYear} />
                </div>
              </div>

              {showActivity && (
                <SchoolActivityModal schoolId={clientId} schoolName={client.label} academicYear={academicYear}
                  onClose={() => setShowActivity(false)} />
              )}

              {activeTab === "info" && (
                <div className="flex flex-col gap-5">
                  <ClientMarkSection client={client} onChanged={c => setClient(prev => ({ ...prev, ...c }))}
                    canMark={!!client.can_mark_client} canRequestUpdate={!!client.can_request_update} />
                  <ContactsSection client={client} onSaved={c => setClient(prev => ({ ...prev, ...c }))} onMeetingsChanged={() => loadMeetings({ silent: true })}
                    canEditDirectly={!!client.can_edit_directly} canRequestUpdate={!!client.can_request_update}
                    canEmail={showCalendarColumn} />
                </div>
              )}

              {activeTab === "meetings" && (
                <div>
                  {summaryModalFor && (
                    <MeetingSummaryModal
                      meeting={summaryModalFor}
                      onClose={() => setSummaryModalFor(null)}
                      onOpenNotes={openNotes}
                      onUploadStarted={meetingId => setMeetings(prev => prev.map(m => (m.id === meetingId ? { ...m, summary_status: "processing" } : m)))}
                    />
                  )}
                  <div className="flex items-center gap-3 mb-4">
                    <button type="button" onClick={addMeeting} className="btn-blue text-sm px-4 py-2 flex items-center gap-2">
                      <span aria-hidden="true">+</span> הוסף פגישה / תיעוד עבודה
                    </button>
                    {!meetingsLoading && !meetingsError && meetings.length > 0 && (
                      <MeetingsExportButtons
                        className="ms-auto"
                        meetings={exportMeetings}
                        buildTable={async ms => entityMeetingsTable(ms, {
                          label: client.client_type === "district" ? "מחוז" : "בעלות",
                          value: (client.client_type === "district" ? client.district : client.authority) || client.label,
                        })}
                        title={`פגישות – ${client.label} – ${academicYear} (${exportMeetings.length})`}
                        fileName={safeExportName(`פגישות_${client.label}_${academicYear}`)}
                        selection={{
                          active: selectable, count: selectedShown.length,
                          onStart: () => { setSelectable(true); setSelectedIds({}); }, onStop: stopSelecting,
                        }}
                      />
                    )}
                  </div>
                  {meetingsLoading ? (
                    <div className="glass-card rounded-2xl p-10 flex justify-center">
                      <div role="status" aria-label="טוען פגישות"><div aria-hidden="true" className="spinner w-8 h-8" /></div>
                    </div>
                  ) : meetingsError ? (
                    <div role="alert" className="glass-card rounded-2xl p-6 text-center">
                      <p className="text-red-600 mb-3">{meetingsError}</p>
                      <button type="button" onClick={() => loadMeetings()} className="btn-blue text-sm px-4 py-2">רענן</button>
                    </div>
                  ) : meetings.length === 0 ? (
                    <div className="glass-card rounded-2xl p-12 text-center">
                      <p className="font-semibold text-slate-700 mb-1">אין פגישות עדיין</p>
                      <p className="text-slate-400 text-sm">לחץ על "הוסף פגישה / תיעוד עבודה" כדי לתעד עבודה על ה{labels.singular}</p>
                    </div>
                  ) : (
                    <MeetingsTable
                      clientSurface="client_card"
                      onDisplayedMeetingsChange={setDisplayedMeetings}
                      selectable={selectable}
                      selectedIds={selectedIds}
                      onToggleSelect={toggleSelect}
                      onToggleSelectAll={toggleSelectAll}
                      entityMode
                      hideReminderColumn
                      meetings={meetings}
                      usersWithAccess={users}
                      usersWithoutAccess={[]}
                      contacts={buildSchoolContacts(client)}
                      onSave={updateMeeting}
                      onMeetingPatched={(id, patch) => setMeetings(prev => prev.map(m => (m.id === id ? { ...m, ...patch } : m)))}
                      onDelete={deleteMeeting}
                      onMeetingMovedYear={meetingId => setMeetings(prev => prev.filter(m => m.id !== meetingId))}
                      onOpenNotes={openNotes}
                      canDeleteMeetings={canDeleteMeetings}
                      showCalendarColumn={showCalendarColumn}
                      onOpenSummary={setSummaryModalFor}
                      aiSummaryEnabled={aiSummaryEnabled}
                      typedAdvisorsFor={() => null}
                      currentUserRole={currentUser?.role}
                      currentUserId={currentUser?.id}
                    />
                  )}
                </div>
              )}

              {activeTab === "calls" && (
                callsLoading ? (
                  <div className="glass-card rounded-2xl p-10 flex justify-center">
                    <div role="status" aria-label="טוען שיחות"><div aria-hidden="true" className="spinner w-8 h-8" /></div>
                  </div>
                ) : callsError ? (
                  <div role="alert" className="glass-card rounded-2xl p-6 text-center">
                    <p className="text-red-600 mb-3">{callsError}</p>
                    <button type="button" onClick={loadCalls} className="btn-blue text-sm px-4 py-2">רענן</button>
                  </div>
                ) : !callsEnabled ? (
                  <div className="glass-card rounded-2xl p-12 text-center">
                    <p className="text-3xl mb-3" aria-hidden="true">📞</p>
                    <p className="font-semibold text-slate-700 mb-1">אינטגרציית השיחות אינה מוגדרת</p>
                    <p className="text-slate-400 text-sm">ניתן להגדיר אינטגרציית שיחות (VOICENTER / EXM) באזור ניהול</p>
                  </div>
                ) : calls.length === 0 ? (
                  <div className="glass-card rounded-2xl p-12 text-center">
                    <p className="text-3xl mb-3" aria-hidden="true">📞</p>
                    <p className="font-semibold text-slate-700 mb-1">אין שיחות להצגה</p>
                    <p className="text-slate-400 text-sm">בטווח שנת הלימודים הנבחרת לא נמצאו שיחות עם אנשי הקשר של ה{labels.singular}</p>
                  </div>
                ) : (
                  <CallsTable calls={calls} hideSchoolColumn canManage={canRemoveCall} schoolId={clientId}
                    cardNoun={`ה${labels.singular}`} cardName={client.label} cardType={client.client_type} />
                )
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
