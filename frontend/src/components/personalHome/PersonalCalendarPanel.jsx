import { useEffect, useRef, useState } from "react";
import axios from "axios";
import DateField from "../DateField";
import { PerformanceDayCard, PerformanceLegend } from "../performance/PerformanceDayCard";
import { addCallItems, addOfficeItems, addOfflineItems } from "../performance/performanceItems";
import { invalidateFreebusyCache } from "../meetings/dayScheduleUtils";
import { SchoolPickerModal } from "../meetings/SchoolPickerCell";
import { StageScopeModal } from "../meetings/StageScopeModal";
import { createPersonalMeeting } from "../meetings/newMeeting";
import { DEFAULT_ACADEMIC_YEAR, getAcademicYearForDate } from "../../constants/academicYears";
import { AddChooserDialog, EventDialog, MeetingPopup, ReadonlyEventDialog, errorText } from "./calendarDialogs";

// אזור אישי → ראשי → "יומן": the user's own day/week as ביצועים shows it (מתוכנן / בפועל), with
// adding and editing: double-click a free time in "מתוכנן" → meeting / general event / "עבודה כללית";
// double-click an item → its meeting row, or its edit dialog. "+ הוסף" does the same from the keyboard.

const INPUT_CLS = "text-sm border border-slate-200 rounded-lg px-2.5 py-1.5 outline-none focus:border-blue-400 bg-white";
const WEEKDAY_LABELS = ["יום א׳", "יום ב׳", "יום ג׳", "יום ד׳", "יום ה׳", "יום ו׳", "שבת"];
const READONLY_HINT = {
  recurring: "זה אירוע חוזר — ניתן לשנות אותו רק ב-Outlook.",
  attendees: "באירוע יש משתתפים נוספים — ניתן לשנות אותו רק ב-Outlook, כדי שכולם יקבלו את העדכון.",
  multi_day: "זה אירוע של יום שלם או של כמה ימים — ניתן לשנות אותו רק ב-Outlook.",
};

function pad(n) { return String(n).padStart(2, "0"); }
function toISODate(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function addDays(dateStr, n) {
  const d = new Date(`${dateStr}T00:00:00`);
  d.setDate(d.getDate() + n);
  return toISODate(d);
}
function startOfWeek(dateStr) {
  const d = new Date(`${dateStr}T00:00:00`);
  d.setDate(d.getDate() - d.getDay());
  return toISODate(d);
}
function dayLabel(dateStr) {
  const d = new Date(`${dateStr}T00:00:00`);
  return `${WEEKDAY_LABELS[d.getDay()]} ${pad(d.getDate())}/${pad(d.getMonth() + 1)}`;
}
function plusMinutes(hm, minutes) {
  const [h, m] = hm.split(":").map(Number);
  const t = Math.min(h * 60 + m + minutes, 23 * 60 + 59);
  return `${pad(Math.floor(t / 60))}:${pad(t % 60)}`;
}
// The next half hour from now ("+ הוסף" without a clicked slot).
function nextHalfHour() {
  const d = new Date();
  const t = Math.min(Math.ceil((d.getHours() * 60 + d.getMinutes()) / 30) * 30, 18 * 60 + 30);
  return `${pad(Math.floor(t / 60))}:${pad(t % 60)}`;
}

function plannedItem(p) {
  const isMeeting = !!p.meeting_id;
  const isLocal = p.source === "local";
  return {
    id: p.id, startHM: p.start, endHM: p.end, date: p.date,
    kind: isMeeting ? "meeting" : isLocal ? "general" : "planned",
    subject: p.subject, meetingStatus: p.meeting_status,
    source: p.source, eventId: p.event_id, localId: p.local_id, meetingId: p.meeting_id,
    readonly: isMeeting ? null : p.readonly,
    hint: isMeeting ? "לחיצה כפולה פותחת את הפגישה" : p.readonly ? READONLY_HINT[p.readonly] : "לחיצה כפולה לעריכה",
  };
}

export default function PersonalCalendarPanel({ userId, role, callsEnabled }) {
  const today = toISODate(new Date());
  const [viewMode, setViewMode] = useState("day");
  const [anchor, setAnchor] = useState(today);
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [plannedByDate, setPlannedByDate] = useState({});
  const [plannedFailed, setPlannedFailed] = useState(false);
  const [actualByDate, setActualByDate] = useState({});
  const [warnings, setWarnings] = useState([]);
  const [schools, setSchools] = useState([]);
  const [dialog, setDialog] = useState(null);
  const [notice, setNotice] = useState("");
  const seqRef = useRef(0);

  const dates = viewMode === "day" ? [anchor] : Array.from({ length: 6 }, (_, i) => addDays(startOfWeek(anchor), i));

  async function load({ silent } = {}) {
    const seq = ++seqRef.current;
    if (!silent) setLoading(true);
    const from = dates[0];
    const to = dates[dates.length - 1];
    const [calRes, callsRes] = await Promise.all([
      axios.get("/personal/calendar", { params: { date_from: from, date_to: to } }).catch(() => null),
      callsEnabled
        ? axios.get("/calls/my-calls", { params: { date_from: `${from}T00:00:00`, date_to: `${to}T23:59:59` } }).catch(() => null)
        : Promise.resolve({ data: { calls: [] } }),
    ]);
    if (seq !== seqRef.current) return;
    const cal = calRes?.data;
    const warn = [];
    if (!cal) warn.push("שגיאה בטעינת היומן — נסו לרענן");
    else {
      if (!cal.offline_ok) warn.push("לא ניתן היה לטעון את העבודה העצמאית על פגישות");
      if (!cal.office_ok) warn.push("לא ניתן היה לטעון את העבודה הכללית");
    }
    if (!callsRes) warn.push("לא ניתן היה לטעון את השיחות");
    setConnected(!!cal?.connected);
    setPlannedFailed(!cal || !cal.planned_ok);
    const planned = {};
    for (const p of cal?.planned || []) (planned[p.date] = planned[p.date] || []).push(plannedItem(p));
    setPlannedByDate(planned);
    const actual = {};
    addCallItems(actual, callsRes?.data?.calls);
    addOfflineItems(actual, cal?.offline);
    addOfficeItems(actual, cal?.office);
    setActualByDate(actual);
    setWarnings(warn);
    setLoading(false);
  }

  // callsEnabled is null until the page knows whether the org has calls — load once, after that.
  useEffect(() => {
    if (callsEnabled === null) return;
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode, anchor, callsEnabled]);

  // Calls and Outlook changes made elsewhere show up without a reload.
  useEffect(() => {
    if (callsEnabled === null) return undefined;
    const t = setInterval(() => { if (document.visibilityState === "visible") load({ silent: true }); }, 60000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode, anchor, callsEnabled]);

  function refresh() {
    invalidateFreebusyCache(userId);
    load({ silent: true });
  }

  const creatingRef = useRef(false);

  function ensureSchools() {
    if (schools.length) return;
    axios.get("/schools/").then(r => setSchools((r.data || []).filter(s => s.status !== "deleted"))).catch(() => {});
  }

  // scope: "all" (the "+ הוסף" button) | "planned" | "actual" (a double-click on that column).
  function openAdd(date, startTime, scope = "all") {
    setNotice("");
    if (scope === "actual") {
      setDialog({ type: "event", mode: "office_work", isNew: true, initial: { date, start: startTime, end: plusMinutes(startTime, 60) } });
      return;
    }
    setDialog({ type: "chooser", date, start: startTime, scope });
  }

  function onChoose(kind) {
    const { date, start } = dialog;
    if (kind === "meeting") {
      ensureSchools();
      setDialog({ type: "pickSchool", date, start });
    } else {
      setDialog({ type: "event", mode: kind, isNew: true, initial: { date, start, end: plusMinutes(start, 60) } });
    }
  }

  async function createMeeting(school, stageScope) {
    // One create at a time — the division window has no busy state of its own.
    if (creatingRef.current) return;
    creatingRef.current = true;
    try { await doCreateMeeting(school, stageScope); } finally { creatingRef.current = false; }
  }

  async function doCreateMeeting(school, stageScope) {
    const { date, start } = dialog;
    const academicYear = getAcademicYearForDate(date) || DEFAULT_ACADEMIC_YEAR;
    const prefill = { meeting_date: date, start_time: start };
    try {
      // The popup gets the create responses themselves: they carry the "זו אותה פגישה?" /
      // "מחליפה או נוספת?" questions, which a fresh read of the meeting doesn't.
      const created = stageScope === "separate"
        ? [await createPersonalMeeting(school, "tichon", { role, userId, academicYear, prefill }),
           await createPersonalMeeting(school, "chativa", { role, userId, academicYear, prefill })]
        : [await createPersonalMeeting(school, stageScope, { role, userId, academicYear, prefill })];
      setDialog({ type: "meeting", meetingId: created[0].id, date, initialMeetings: created });
      refresh();
    } catch (err) {
      setDialog(null);
      setNotice(errorText(err, "יצירת הפגישה נכשלה — נסו שוב"));
    }
  }

  // Returns the create promise: the picker keeps its "יוצר..." state (confirm disabled) until it
  // settles — without it a second click during the slow create made the meeting twice.
  function onPickSchool(school) {
    if (school.stage === "sheshshnati") { setDialog(d => ({ ...d, type: "stageScope", school })); return undefined; }
    return createMeeting(school, null);
  }

  function onItemDoubleClick(item) {
    setNotice("");
    if (item.kind === "office") {
      setDialog({ type: "event", mode: "office_work", isNew: false, localId: item.localId,
        initial: { date: item.date, start: item.startHM, end: item.endHM, title: item.subject, details: item.details } });
      return;
    }
    if (item.meetingId) {
      ensureSchools();
      setDialog({ type: "meeting", meetingId: item.meetingId, date: item.date });
      return;
    }
    if (item.readonly) { setDialog({ type: "readonly", item }); return; }
    if (item.source === "local") {
      setDialog({ type: "event", mode: "general", isNew: false, localId: item.localId,
        initial: { date: item.date, start: item.startHM, end: item.endHM, title: item.subject } });
      return;
    }
    if (item.source === "outlook") {
      // An event made here edits through its own row; any other one straight in Outlook.
      setDialog({ type: "event", mode: item.localId ? "general" : "outlook", isNew: false, localId: item.localId, eventId: item.eventId,
        initial: { date: item.date, start: item.startHM, end: item.endHM, title: item.subject } });
    }
  }

  async function saveEvent(values) {
    const d = dialog;
    if (d.isNew) await axios.post("/personal/events", { kind: d.mode, ...values });
    else if (d.localId) await axios.patch(`/personal/events/${d.localId}`, values);
    else await axios.patch(`/personal/outlook-events/${encodeURIComponent(d.eventId)}`, values);
    setDialog(null);
    refresh();
  }

  async function deleteEvent() {
    const d = dialog;
    if (d.localId) await axios.delete(`/personal/events/${d.localId}`);
    else await axios.delete(`/personal/outlook-events/${encodeURIComponent(d.eventId)}`);
    setDialog(null);
    refresh();
  }

  function shift(direction) {
    setAnchor(a => addDays(a, direction * (viewMode === "day" ? 1 : 7)));
  }

  return (
    <div dir="rtl" className="flex flex-col gap-2 h-full min-h-0">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => shift(-1)} aria-label={viewMode === "day" ? "היום הקודם" : "השבוע הקודם"} className="btn-ghost text-sm px-2.5 py-1.5 rounded-lg">▶</button>
          <button type="button" onClick={() => setAnchor(today)} className="btn-ghost text-sm px-2.5 py-1.5 rounded-lg">היום</button>
          <button type="button" onClick={() => shift(1)} aria-label={viewMode === "day" ? "היום הבא" : "השבוע הבא"} className="btn-ghost text-sm px-2.5 py-1.5 rounded-lg">◀</button>
        </div>
        <div>
          <label htmlFor="home-cal-date" className="sr-only">תאריך</label>
          <DateField id="home-cal-date" value={anchor} onChange={v => { if (v) setAnchor(v); }} className={INPUT_CLS + " w-32"} />
        </div>
        <div>
          <label htmlFor="home-cal-view" className="sr-only">תצוגה</label>
          <select id="home-cal-view" value={viewMode} onChange={e => setViewMode(e.target.value)} className={INPUT_CLS}>
            <option value="day">יום</option>
            <option value="week">שבוע</option>
          </select>
        </div>
        <button type="button" onClick={() => openAdd(anchor, nextHalfHour())} className="btn-blue text-sm px-3 py-1.5 rounded-lg">+ הוסף</button>
        {/* The color legend opens on hover / keyboard focus, so it takes no room. */}
        <span className="relative group self-center">
          <button type="button" aria-label="מקרא צבעים" aria-describedby="home-cal-legend"
            className="w-6 h-6 rounded-full border border-slate-300 bg-white text-slate-500 text-xs font-bold flex items-center justify-center hover:bg-slate-50">
            ?
          </button>
          <div id="home-cal-legend" role="tooltip"
            className="invisible opacity-0 group-hover:visible group-hover:opacity-100 group-focus-within:visible group-focus-within:opacity-100 transition-opacity absolute top-full mt-1.5 end-0 z-30 bg-white border border-slate-200 rounded-xl shadow-xl p-3 w-max">
            <p className="font-bold text-sm text-slate-800 mb-2">מקרא צבעים</p>
            <PerformanceLegend stacked />
          </div>
        </span>
      </div>
      <p className="text-xs text-slate-500 text-right">לחיצה כפולה על שעה פנויה: ב"מתוכנן" — פגישה או מופע כללי, ב"בפועל" — עבודה כללית. על פריט — פתיחה / עריכה.</p>
      {notice && <p role="alert" className="text-sm text-red-600">{notice}</p>}
      {plannedFailed && !loading && (
        <p role="alert" className="text-xs text-amber-700">
          {connected ? "לא ניתן היה לקרוא את יומן ה-Outlook שלך כרגע — עמודת \"מתוכנן\" חסרה." : "לא ניתן היה לטעון את הפגישות המתוכננות."}
        </p>
      )}
      {warnings.map(w => <p key={w} role="alert" className="text-xs text-red-600">{w}</p>)}

      {loading ? (
        <div role="status" aria-label="טוען יומן" className="flex-1 flex items-center justify-center py-10">
          <div aria-hidden="true" className="spinner w-8 h-8" />
        </div>
      ) : (
        <div className="flex gap-3 overflow-x-auto flex-1 min-h-[460px] pb-1">
          {dates.map(d => (
            <PerformanceDayCard
              key={d}
              dayLabel={dayLabel(d)}
              plannedItems={plannedByDate[d] || []}
              actualItems={actualByDate[d] || []}
              plannedFailed={plannedFailed}
              width={viewMode === "day" ? "100%" : 300}
              height="100%"
              onSlotDoubleClick={(hm, column) => openAdd(d, hm, column)}
              onItemDoubleClick={it => onItemDoubleClick({ ...it, date: it.date || d })}
              columnDivider
            />
          ))}
        </div>
      )}

      {dialog?.type === "chooser" && (
        <AddChooserDialog date={dialog.date} startTime={dialog.start} connected={connected} scope={dialog.scope} onChoose={onChoose} onCancel={() => setDialog(null)} />
      )}
      {dialog?.type === "pickSchool" && (
        <SchoolPickerModal schools={schools} onConfirm={onPickSchool} onCancel={() => setDialog(null)} includeClientEntities />
      )}
      {dialog?.type === "stageScope" && (
        <StageScopeModal schoolName={dialog.school.name} onChoose={scope => createMeeting(dialog.school, scope)} onCancel={() => setDialog(null)} />
      )}
      {dialog?.type === "event" && (
        <EventDialog key={`${dialog.mode}-${dialog.localId || dialog.eventId || "new"}`} mode={dialog.mode} isNew={dialog.isNew}
          initial={dialog.initial} connected={connected} onSave={saveEvent} onDelete={dialog.isNew ? null : deleteEvent}
          onCancel={() => setDialog(null)} />
      )}
      {dialog?.type === "readonly" && <ReadonlyEventDialog item={dialog.item} onClose={() => setDialog(null)} />}
      {dialog?.type === "meeting" && (
        <MeetingPopup meetingId={dialog.meetingId} date={dialog.date} initialMeetings={dialog.initialMeetings} userId={userId} role={role} schools={schools}
          connected={connected} onClose={() => { setDialog(null); refresh(); }} onChanged={refresh} />
      )}
    </div>
  );
}
