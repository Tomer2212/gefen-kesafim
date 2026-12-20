import { useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import DateField from "../DateField";
import { normalizeTimeValue } from "../meetings/TimeInput";
import { DeleteMeetingModal } from "../meetings/DeleteMeetingModal";
import { MeetingsTable } from "../meetings/MeetingsTable";
import { MeetingSummaryModal } from "../meetings/MeetingSummaryModal";
import { schoolLabel } from "../meetings/SchoolPickerCell";
import { buildSchoolContacts } from "../meetings/schoolContacts";
import { useMeetingNotes } from "../../context/MeetingNotesContext";
import { useAiSummaryEnabled } from "../../hooks/useAiSummaryEnabled";

const INPUT_CLS = "w-full text-sm border border-slate-200 rounded-lg px-2.5 py-1.5 outline-none focus:border-blue-400 bg-white";
const OVERLAY = "fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/30 backdrop-blur-sm";

function formatDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

export function errorText(e, fallback) {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return fallback;
}

// What to add at a free time. scope "planned" (double-click on "מתוכנן") = meeting / general event;
// scope "all" (the "+ הוסף" button) = those under "מתוכנן" and "עבודה כללית" apart under "בפועל".
// A double-click on "בפועל" has one option only, so it opens the office-work dialog directly.
export function AddChooserDialog({ date, startTime, connected, scope = "all", onChoose, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const planned = [
    { kind: "meeting", title: "פגישה", text: "פגישה עם בית ספר, מחוז או בעלות. תתווסף לרשימת הפגישות שלך" + (connected ? " וליומן." : ".") },
    { kind: "general", title: "מופע כללי", text: connected ? "למשל חופשה או ארוחת צהריים. יתווסף ליומן שלך (Outlook) בעמודת \"מתוכנן\"." : "למשל חופשה או ארוחת צהריים. יוצג בעמודת \"מתוכנן\"." },
  ];
  const actual = [
    { kind: "office_work", title: "עבודה כללית", text: "עבודה שלא קשורה לפגישה (דוחות, הכנת קבצים...). תוצג בעמודת \"בפועל\" ובדוח הביצועים. לא נשלחת ליומן." },
  ];
  const optionButton = o => (
    <button key={o.kind} type="button" onClick={() => onChoose(o.kind)}
      className="w-56 text-right rounded-xl border border-slate-200 hover:border-blue-400 hover:bg-blue-50 px-4 py-3 transition-colors">
      <div className="font-semibold text-slate-800">{o.title}</div>
      <div className="text-xs text-slate-500 mt-0.5">{o.text}</div>
    </button>
  );
  const group = (label, options) => (
    <div className="flex flex-col gap-1.5">
      {label && <p className="text-sm font-semibold text-slate-700">{label}</p>}
      <div className="flex flex-wrap items-stretch gap-2">{options.map(optionButton)}</div>
    </div>
  );
  return (
    <div className={OVERLAY} dir="rtl" onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="cal-add-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-5 w-fit max-w-full flex flex-col gap-3">
        <h2 id="cal-add-title" className="text-base font-bold text-slate-800">
          מה להוסיף ב-{formatDate(date)} בשעה <span dir="ltr">{startTime}</span>?
        </h2>
        {scope === "planned" ? group(null, planned) : (
          <div className="flex flex-wrap items-start gap-x-10 gap-y-4">
            {group("מתוכנן", planned)}
            {group("בפועל", actual)}
          </div>
        )}
        <button type="button" onClick={onCancel} className="self-start text-sm text-slate-500 hover:text-slate-800">ביטול</button>
      </div>
    </div>
  );
}

// Add / edit a general event, "עבודה כללית", or an Outlook event made outside the app.
// mode: "general" | "office_work" | "outlook". `initial` = {date, start, end, title, details}.
// onSave(values) and onDelete() return promises; a failure keeps the dialog open with the reason.
export function EventDialog({ mode, isNew, initial, connected, onSave, onDelete, onCancel }) {
  const [date, setDate] = useState(initial.date || "");
  const [start, setStart] = useState(initial.start || "");
  const [end, setEnd] = useState(initial.end || "");
  const [title, setTitle] = useState(initial.title ?? (mode === "office_work" ? "עבודה משרדית" : ""));
  const [details, setDetails] = useState(initial.details || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const { ref, handleKeyDown } = useFocusTrap(onCancel);

  const heading = mode === "office_work"
    ? (isNew ? "הוספת עבודה כללית" : "עריכת עבודה כללית")
    : mode === "outlook" ? "עריכת אירוע ביומן" : (isNew ? "הוספת מופע כללי" : "עריכת מופע כללי");
  const writesOutlook = mode === "outlook" || (mode === "general" && connected);

  async function submit(e) {
    e.preventDefault();
    const s = normalizeTimeValue(start);
    const en = normalizeTimeValue(end);
    if (!date || !s || !en) { setError("יש למלא תאריך, שעת התחלה ושעת סיום"); return; }
    if (en <= s) { setError("שעת הסיום חייבת להיות אחרי שעת ההתחלה"); return; }
    if (!title.trim()) { setError("יש לכתוב כותרת"); return; }
    if (mode === "office_work" && details.trim().length < 10) { setError("יש לפרט את העבודה שבוצעה (לפחות 10 תווים)"); return; }
    setBusy(true);
    setError("");
    try {
      await onSave({ event_date: date, start_time: s, end_time: en, title: title.trim(), details: details.trim() || null });
    } catch (err) {
      setError(errorText(err, "השמירה נכשלה — נסו שוב"));
      setBusy(false);
    }
  }

  async function doDelete() {
    setConfirmDelete(false);
    setBusy(true);
    setError("");
    try {
      await onDelete();
    } catch (err) {
      setError(errorText(err, "המחיקה נכשלה — נסו שוב"));
      setBusy(false);
    }
  }

  return (
    <div className={OVERLAY} dir="rtl">
      <form ref={ref} role="dialog" aria-modal="true" aria-labelledby="cal-event-title" onKeyDown={handleKeyDown} onSubmit={submit}
        className={`bg-white rounded-2xl shadow-2xl p-5 max-w-full flex flex-col gap-3 ${mode === "office_work" ? "w-[560px]" : "w-[420px]"}`}>
        <h2 id="cal-event-title" className="text-base font-bold text-slate-800">{heading}</h2>
        <div className="grid grid-cols-3 gap-2">
          <div>
            <label htmlFor="cal-ev-date" className="block text-xs font-medium text-slate-500 mb-1">תאריך</label>
            <DateField id="cal-ev-date" value={date} onChange={v => setDate(v || "")} className={INPUT_CLS} />
          </div>
          <div>
            <label htmlFor="cal-ev-start" className="block text-xs font-medium text-slate-500 mb-1">משעה</label>
            <input id="cal-ev-start" type="text" inputMode="numeric" dir="ltr" maxLength={5} value={start} placeholder="09:00"
              onChange={e => setStart(e.target.value.replace(/[^\d:]/g, ""))} onBlur={() => setStart(normalizeTimeValue(start))} className={INPUT_CLS} />
          </div>
          <div>
            <label htmlFor="cal-ev-end" className="block text-xs font-medium text-slate-500 mb-1">עד שעה</label>
            <input id="cal-ev-end" type="text" inputMode="numeric" dir="ltr" maxLength={5} value={end} placeholder="10:00"
              onChange={e => setEnd(e.target.value.replace(/[^\d:]/g, ""))} onBlur={() => setEnd(normalizeTimeValue(end))} className={INPUT_CLS} />
          </div>
        </div>
        <div>
          <label htmlFor="cal-ev-title" className="block text-xs font-medium text-slate-500 mb-1">כותרת</label>
          <input id="cal-ev-title" type="text" maxLength={200} value={title} onChange={e => setTitle(e.target.value)}
            placeholder={mode === "office_work" ? "עבודה משרדית" : "למשל: חופשה"} className={INPUT_CLS} />
        </div>
        {mode === "office_work" && (
          <div>
            <label htmlFor="cal-ev-details" className="block text-xs font-medium text-slate-500 mb-1">מה נעשה? (פירוט)</label>
            <textarea id="cal-ev-details" rows={8} maxLength={5000} value={details} onChange={e => setDetails(e.target.value)}
              placeholder="למשל: הכנת דוח ביצוע תקציב לבתי הספר במחוז מרכז, עדכון קבצי תכנון..." className={INPUT_CLS + " resize-y min-h-[10rem]"} />
          </div>
        )}
        <p className="text-xs text-slate-500">
          {mode === "office_work"
            ? "יוצג בעמודת \"בפועל\" שלך ובדוח הביצועים של המנהלים. לא נשלח ליומן."
            : writesOutlook ? "השינוי יישמר גם ביומן ה-Outlook שלך." : "יישמר במערכת ויוצג בעמודת \"מתוכנן\"."}
        </p>
        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        <div className="flex items-center gap-2">
          <button type="submit" disabled={busy} className="btn-blue text-sm px-4 py-2 rounded-lg disabled:opacity-60">
            {busy ? "שומר..." : "שמור"}
          </button>
          <button type="button" onClick={onCancel} disabled={busy} className="btn-ghost text-sm px-4 py-2 rounded-lg">ביטול</button>
          {!isNew && onDelete && (
            <button type="button" onClick={() => setConfirmDelete(true)} disabled={busy}
              className="ms-auto text-sm text-red-600 hover:underline">מחק</button>
          )}
        </div>
      </form>
      {confirmDelete && (
        <DeleteMeetingModal
          titleText={mode === "office_work" ? "מחיקת עבודה כללית" : "מחיקת אירוע"}
          confirmText={mode === "office_work"
            ? "הדיווח יימחק לצמיתות וייעלם גם מדוח הביצועים. לא ניתן לשחזר פעולה זו."
            : writesOutlook ? "האירוע יימחק לצמיתות גם מיומן ה-Outlook שלך. לא ניתן לשחזר פעולה זו." : "האירוע יימחק לצמיתות. לא ניתן לשחזר פעולה זו."}
          onConfirm={doDelete}
          onCancel={() => setConfirmDelete(false)}
        />
      )}
    </div>
  );
}

// A read-only calendar event (recurring / with other attendees): say why and where to change it.
export function ReadonlyEventDialog({ item, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className={OVERLAY} dir="rtl" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="cal-ro-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-5 w-[380px] max-w-full flex flex-col gap-3">
        <h2 id="cal-ro-title" className="text-base font-bold text-slate-800 break-words">{item.subject}</h2>
        <p className="text-sm text-slate-600"><span dir="ltr">{item.startHM}–{item.endHM}</span></p>
        <p className="text-sm text-slate-700">{item.hint}</p>
        <button type="button" onClick={onClose} className="self-start btn-ghost text-sm px-4 py-2 rounded-lg">סגור</button>
      </div>
    </div>
  );
}

// One meeting, as its row in the meetings table — every action of the row (edit, notes, offline
// work, status, delete…) works here exactly as in the "פגישות" tab. The meeting is read through
// /schools/meetings/my, so it opens only for a meeting the user performs.
// initialMeetings = meetings just created from the calendar (their create responses), shown as they are.
export function MeetingPopup({ meetingId, date, initialMeetings, userId, role, schools, connected, onClose, onChanged }) {
  const [meetings, setMeetings] = useState(() => initialMeetings || []);
  const [status, setStatus] = useState(initialMeetings?.length ? "ready" : "loading"); // loading | ready | missing | error
  const meeting = meetings.find(m => m.id === meetingId) || meetings[0] || null;
  const [summaryFor, setSummaryFor] = useState(null);
  const { openMeetingNotes } = useMeetingNotes();
  const aiSummaryEnabled = useAiSummaryEnabled();
  // The row saves when focus leaves it — closing (Esc / ✕) first takes focus off the field being
  // edited, so its change is sent before the popup goes away.
  function close() {
    document.activeElement?.blur?.();
    setTimeout(onClose, 0);
  }
  const { ref, handleKeyDown: trapKeyDown } = useFocusTrap(close);
  // The row opens its own dialogs (delete, "same meeting?", ...) inside this one: their keys are
  // theirs — Esc there must close only them, and Tab must stay in them.
  function handleKeyDown(e) {
    if (e.target.closest?.('[role="dialog"], [role="alertdialog"]') !== ref.current) return;
    trapKeyDown(e);
  }
  const patchMeeting = (id, patch) => setMeetings(prev => prev.map(m => (m.id === id ? { ...m, ...patch } : m)));

  useEffect(() => {
    if (initialMeetings?.length) return undefined;
    let cancelled = false;
    axios.get("/schools/meetings/my", { params: { date_from: date, date_to: date } })
      .then(r => {
        if (cancelled) return;
        const m = (r.data || []).find(x => x.id === meetingId);
        setMeetings(m ? [m] : []);
        setStatus(m ? "ready" : "missing");
      })
      .catch(() => { if (!cancelled) setStatus("error"); });
    return () => { cancelled = true; };
  }, [meetingId, date, initialMeetings]);

  function openNotes(m) {
    openMeetingNotes({ meetingId: m.id, schoolId: m.school_id, schoolName: m.school_name, schoolAuthority: m.school_authority, schoolSymbol: m.school_symbol });
  }

  async function save(draft) {
    const { id, school_id, reminder_enabled, ...rest } = draft;
    const payload = {
      ...rest,
      ...(draft.status ? { status_changed: true } : {}),
      start_time: normalizeTimeValue(draft.start_time) || null,
      end_time: normalizeTimeValue(draft.end_time) || null,
    };
    const res = await axios.put(`/schools/${school_id}/meetings/${id}`, payload, { headers: { "X-Client-Surface": "personal" } });
    patchMeeting(id, res.data);
    onChanged();
    return res.data;
  }

  async function remove(id, { confirmAll } = {}) {
    const m = meetings.find(x => x.id === id);
    await axios.delete(`/schools/${m.school_id}/meetings/${id}`, { params: confirmAll ? { confirm_all: true } : {} });
    onChanged();
    const rest = meetings.filter(x => x.id !== id);
    if (rest.length) setMeetings(rest);
    else onClose();
  }

  return (
    <div className={OVERLAY} dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="cal-meeting-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-5 w-[min(96vw,1500px)] max-h-[90vh] flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <h2 id="cal-meeting-title" className="text-base font-bold text-slate-800">
            {meeting ? `פגישה — ${meeting.school_name || ""}` : "פגישה"}
          </h2>
          <button type="button" onClick={close} aria-label="סגור" className="text-slate-400 hover:text-slate-700 p-1 rounded">
            <svg aria-hidden="true" width="14" height="14" viewBox="0 0 12 12"><path d="M10.5 1.5L1.5 10.5M1.5 1.5L10.5 10.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
          </button>
        </div>
        <div className="overflow-auto min-h-0">
          {status === "loading" && <div role="status" aria-label="טוען פגישה" className="text-sm text-slate-400 py-6 text-center">טוען...</div>}
          {status === "error" && <p role="alert" className="text-sm text-red-600">שגיאה בטעינת הפגישה — נסו שוב.</p>}
          {status === "missing" && (
            <p role="alert" className="text-sm text-slate-700">
              הפגישה לא נמצאה ברשימת הפגישות שלך — ייתכן שאינך יועץ מבצע בה, או שהיא נמחקה. אפשר לפתוח אותה מכרטיס בית הספר.
            </p>
          )}
          {status === "ready" && meeting && (
            <MeetingsTable
              clientSurface="personal"
              meetings={meetings}
              initialExpandedIds={[meeting.id]}
              usersWithAccess={[]}
              usersWithoutAccess={[]}
              contactsFor={m => {
                const s = schools.find(x => x.id === m.school_id);
                return s ? buildSchoolContacts(s) : null;
              }}
              schoolStageFor={m => schools.find(s => s.id === m.school_id)?.stage}
              onSave={save}
              onMeetingPatched={(id, patch) => { patchMeeting(id, patch); onChanged(); }}
              onDelete={remove}
              currentUserRole={role}
              currentUserId={userId}
              onMeetingMovedYear={() => { onChanged(); onClose(); }}
              onOpenNotes={openNotes}
              onRequestAccess={() => {}}
              canDeleteMeetings={role === "owner" || role === "manager"}
              showSchoolColumn
              schoolLabelFor={m => schoolLabel({ name: m.school_name, symbol: m.school_symbol, city: m.school_city })}
              hideAdvisorColumn
              showCalendarColumn={connected}
              onOpenSummary={setSummaryFor}
              aiSummaryEnabled={aiSummaryEnabled}
            />
          )}
        </div>
      </div>
      {summaryFor && (
        <MeetingSummaryModal meeting={summaryFor} onClose={() => setSummaryFor(null)} onOpenNotes={openNotes}
          onUploadStarted={id => patchMeeting(id, { summary_status: "processing" })} />
      )}
    </div>
  );
}
