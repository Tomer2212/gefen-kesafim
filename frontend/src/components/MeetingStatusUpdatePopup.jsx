import { useState } from "react";
import axios from "axios";
import OfflineOverlapModal, { offlineOverlapOf } from "./meetings/OfflineOverlapModal";

const STATUS_OPTIONS_NO = [
  { value: "postponed", label: "נדחתה", color: "#1d4ed8", bg: "#eff6ff", border: "#bfdbfe" },
  { value: "cancelled", label: "בוטלה", color: "#b91c1c", bg: "#fef2f2", border: "#fecaca" },
  { value: "other",     label: "אחר",   color: "#475569", bg: "#f8fafc", border: "#e2e8f0" },
];

const STATUS_LABEL = { postponed: "נדחתה", cancelled: "בוטלה", other: "אחר" };
const SURFACE = { headers: { "X-Client-Surface": "status_popup" } };
const CALLS_ONLY_HINT = "זמן הפגישה כלל רק את השיחות שזוהו, בלי עבודה עצמאית נוספת. אין צורך להגדיר זמן.";
const CALLS_PENDING_HINT = "זמן הפגישה כלל רק שיחות, בלי עבודה עצמאית נוספת. הפגישה תסומן \"בוצעה\" ברגע שהשיחות ייקלטו במערכת.";

function shortDate(iso) {
  const [, m, d] = String(iso || "").split("-");
  return d && m ? `${d}/${m}` : "";
}

function minutesLabel(seconds) {
  return `${Math.max(1, Math.round((seconds || 0) / 60))} דק'`;
}

// The end-of-meeting popup. `reminder.prompt_mode` (the org's "חלונית סוף פגישה" setting,
// backend meeting_end_prompts.py): "times" = the answer writes the meeting's hours (as before);
// "offline" = the planned hours stay and the answer is reported as the advisor's own offline work,
// split around the meeting's calls (POST …/end-report). `prompt_dismiss` "until_answered" turns ✕
// into "אחר כך" (the popup comes back).
export default function MeetingStatusUpdatePopup({ reminder, onDismiss, onSuccess }) {
  const offlineMode = reminder.prompt_mode === "offline";
  const untilAnswered = reminder.prompt_dismiss === "until_answered";
  // Re-read when "זמן שונה" opens: a call may be linked after the popup appeared.
  const [calls, setCalls] = useState({ count: reminder.my_calls_count || 0, seconds: reminder.my_calls_seconds || 0 });
  const callsCount = calls.count;
  const [view, setView] = useState("main"); // "main" | "no" | "time"
  const [selectedStatus, setSelectedStatus] = useState(null);
  const [noteText, setNoteText] = useState("");
  const [details, setDetails] = useState("");
  const [newStartTime, setNewStartTime] = useState(reminder.start_time || "");
  const [newEndTime, setNewEndTime] = useState(reminder.end_time || "");
  const [updating, setUpdating] = useState(false);
  const [error, setError] = useState("");
  // The reported time overlaps the advisor's offline work in another meeting — fix it in "זמן שונה".
  const [overlap, setOverlap] = useState(null);
  // "לא" path: the status is saved first, then the note; if only the note fails, a retry sends just the note.
  const [statusSaved, setStatusSaved] = useState(false);
  const [noteFailed, setNoteFailed] = useState(false);

  function recordPrompt(action, answer) {
    return axios.post(`/schools/meetings/${reminder.id}/end-prompt`, { action, answer }).catch(() => {});
  }

  function finish(message, answer) {
    if (answer) recordPrompt("answered", answer);
    onSuccess?.(message);
    onDismiss(reminder.id);
  }

  function close() {
    recordPrompt("later");
    onDismiss(reminder.id);
  }

  function openTimeView() {
    setError("");
    setView("time");
    if (!offlineMode) return;
    axios.get(`/schools/meetings/${reminder.id}/end-prompt/calls`)
      .then(res => setCalls({ count: res.data?.my_calls_count || 0, seconds: res.data?.my_calls_seconds || 0 }))
      .catch(() => {});
  }

  function failText(err) {
    const detail = err?.response?.data?.detail;
    return typeof detail === "string" ? detail : "שגיאה בעדכון — נסה שוב";
  }

  async function run(fn) {
    setUpdating(true);
    setError("");
    try {
      await fn();
    } catch (err) {
      const hit = offlineOverlapOf(err);
      if (hit) {
        setOverlap(hit);
        if (view === "main") setView("time");
      } else {
        setError(failText(err));
      }
      setUpdating(false);
    }
  }

  function report(kind, extra = {}) {
    return run(async () => {
      const res = await axios.post(`/schools/${reminder.school_id}/meetings/${reminder.id}/end-report`,
        { kind, details: details.trim() || null, ...extra });
      finish(res.data?.waiting_for_calls
        ? "נשמר — הפגישה תסומן כבוצעה ברגע שהשיחות ייקלטו"
        : kind === "calls_only" ? "הפגישה סומנה כבוצעה — נספר רק זמן השיחות" : "זמן העבודה נרשם והפגישה סומנה כבוצעה");
    });
  }

  function handleYes() {
    // A meeting with no planned start has no span to report — ask for the hours instead.
    if (offlineMode && !reminder.start_time) return openTimeView();
    if (offlineMode) return report("yes");
    return run(async () => {
      await axios.patch(`/schools/${reminder.school_id}/meetings/${reminder.id}`, { status: "completed" }, SURFACE);
      finish("סטטוס הפגישה עודכן בהצלחה לבוצעה!", "yes");
    });
  }

  function handleUpdateTime() {
    if (!newStartTime || !newEndTime) return;
    if (offlineMode) return report("other_time", { start_time: newStartTime, end_time: newEndTime });
    return run(async () => {
      await axios.patch(`/schools/${reminder.school_id}/meetings/${reminder.id}`, {
        status: "completed", start_time: newStartTime, end_time: newEndTime,
      }, SURFACE);
      finish("סטטוס הפגישה עודכן בהצלחה לבוצעה!", "other_time");
    });
  }

  async function handleUpdateNo() {
    if (!selectedStatus || !noteText.trim()) return;
    setUpdating(true);
    setError("");
    try {
      // On a retry after a failed note, the status is already saved — only the note is re-sent.
      if (!statusSaved) {
        await axios.patch(`/schools/${reminder.school_id}/meetings/${reminder.id}`, { status: selectedStatus }, SURFACE);
        setStatusSaved(true);
      }
    } catch (err) {
      setError(failText(err));
      setUpdating(false);
      return;
    }
    try {
      // The explanation is added as one more note in the meeting's notes window (📝) — the server
      // records the author and time, and existing notes are never touched.
      await axios.post(`/schools/${reminder.school_id}/meetings/${reminder.id}/notes`, { content: noteText.trim() });
      finish(`סטטוס הפגישה עודכן בהצלחה ל${STATUS_LABEL[selectedStatus] || selectedStatus}!`, "no");
    } catch {
      setNoteFailed(true);
      setUpdating(false);
    }
  }

  const canSubmitNo   = selectedStatus && noteText.trim().length > 0;
  const canSubmitTime = newStartTime && newEndTime && newEndTime > newStartTime;
  const dateLabel = shortDate(reminder.meeting_date);
  const errorLine = error && <p role="alert" className="text-xs text-red-500 mb-2">{error}</p>;
  const callsLine = offlineMode && callsCount > 0 && (
    <p className="text-[11px] text-slate-500 mb-2">
      נקלטו {callsCount === 1 ? "שיחה אחת" : `${callsCount} שיחות`} ({minutesLabel(calls.seconds)}) — הזמן שלהן לא ייספר פעמיים
    </p>
  );
  const detailsField = offlineMode && (
    <div className="mb-3">
      <label htmlFor={`details-${reminder.id}`} className="text-xs text-slate-500 block mb-1">פירוט (לא חובה)</label>
      <textarea
        id={`details-${reminder.id}`}
        value={details}
        onChange={e => setDetails(e.target.value)}
        placeholder="מה נעשה בפגישה?"
        rows={2}
        className="w-full text-sm border border-slate-200 rounded-lg px-3 py-2 resize-none focus:outline-none focus:ring-2 focus:ring-blue-300"
      />
    </div>
  );

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={`status-upd-title-${reminder.id}`}
      dir="rtl"
      className="bg-white border border-slate-200 rounded-xl shadow-2xl w-80 max-w-[calc(100vw-2rem)] overflow-visible"
    >
      {/* Header */}
      <div className="bg-sky-50 border-b border-sky-100 px-4 py-2.5 flex items-center gap-2 rounded-t-xl">
        <span className="text-base" aria-hidden="true">🔔</span>
        <h3
          id={`status-upd-title-${reminder.id}`}
          className="text-sm font-bold text-sky-800 flex-1"
        >
          עדכון סטטוס פגישה
        </h3>
        {untilAnswered ? (
          <button
            onClick={close}
            title="החלונית תחזור בעוד חצי שעה או בכניסה הבאה"
            className="text-xs font-medium text-sky-700 hover:text-sky-900 hover:underline px-1"
          >
            אחר כך
          </button>
        ) : (
          <button
            aria-label="סגור"
            onClick={close}
            className="text-sky-600 hover:text-sky-800 p-0.5 rounded"
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <path d="M12 2L2 12M2 2L12 12" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
            </svg>
          </button>
        )}
      </div>

      {overlap && <OfflineOverlapModal overlap={overlap} onClose={() => setOverlap(null)} />}
      <div className="px-4 py-3">
        {view === "main" && (
          <>
            <p className="text-sm text-slate-700 mb-2">
              האם הפגישה עם{" "}
              <span className="font-semibold">{reminder.school_name}</span>{" "}
              {dateLabel && <>מתאריך <span className="font-semibold" dir="ltr">{dateLabel}</span>{" "}</>}
              בוצעה כמתוכנן מ-
              <span className="font-semibold">{reminder.start_time}</span>{" "}
              עד{" "}
              <span className="font-semibold">{reminder.end_time}</span>?
            </p>
            {callsLine}
            {detailsField}
            {errorLine}
            <div className="grid grid-cols-3 gap-1.5">
              <button
                disabled={updating}
                onClick={handleYes}
                className="text-xs font-medium px-2 py-2 rounded-lg border border-green-200 bg-green-50 text-green-700 hover:bg-green-100 whitespace-nowrap transition-colors disabled:opacity-50"
              >
                כן
              </button>
              <button
                disabled={updating}
                onClick={() => { setError(""); setView("no"); }}
                className="text-xs font-medium px-2 py-2 rounded-lg border border-red-200 bg-red-50 text-red-700 hover:bg-red-100 whitespace-nowrap transition-colors"
              >
                לא
              </button>
              <button
                disabled={updating}
                onClick={openTimeView}
                className="text-xs font-medium px-2 py-2 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 whitespace-nowrap transition-colors"
              >
                זמן שונה
              </button>
            </div>
          </>
        )}

        {view === "no" && (
          <>
            <p className="text-xs text-slate-500 mb-2">בחר סטטוס:</p>
            <div className="flex gap-1.5 mb-3">
              {STATUS_OPTIONS_NO.map(opt => (
                <button
                  key={opt.value}
                  disabled={statusSaved}
                  onClick={() => setSelectedStatus(opt.value)}
                  className="flex-1 text-xs font-medium px-2 py-1.5 rounded-lg border transition-colors disabled:cursor-not-allowed"
                  style={{
                    backgroundColor: selectedStatus === opt.value ? opt.bg : "white",
                    color: selectedStatus === opt.value ? opt.color : "#64748b",
                    borderColor: selectedStatus === opt.value ? opt.border : "#e2e8f0",
                  }}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <label
              htmlFor={`note-${reminder.id}`}
              className="text-xs text-slate-500 block mb-1"
            >
              הערה <span className="text-red-500">*</span>
            </label>
            <textarea
              id={`note-${reminder.id}`}
              value={noteText}
              onChange={e => setNoteText(e.target.value)}
              placeholder="פרט את סיבת הדחיה / ביטול..."
              rows={3}
              className="w-full text-sm border border-slate-200 rounded-lg px-3 py-2 resize-none focus:outline-none focus:ring-2 focus:ring-blue-300"
            />

            {error && <p role="alert" className="text-xs text-red-500 mt-1">{error}</p>}
            {noteFailed && (
              <p role="alert" className="text-xs text-red-500 mt-1">הסטטוס עודכן, אבל ההערה לא נשמרה — לחץ "שמור הערה" כדי לנסות שוב</p>
            )}
            <div className="flex items-center justify-between mt-2">
              {statusSaved ? <span /> : (
                <button
                  onClick={() => setView("main")}
                  className="text-xs text-slate-400 hover:text-slate-600"
                >
                  ← חזרה
                </button>
              )}
              <button
                disabled={!canSubmitNo || updating}
                onClick={handleUpdateNo}
                className="text-xs font-semibold px-3 py-1.5 rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40 transition-colors"
              >
                {statusSaved ? "שמור הערה" : "עדכן סטטוס"}
              </button>
            </div>
          </>
        )}

        {view === "time" && (
          <>
            <p className="text-xs text-slate-500 mb-2">
              {offlineMode
                ? "מתי עבדת בפועל על הפגישה? הזמן יירשם כעבודה עצמאית שלך — שעות התכנון לא ישתנו, וזמן השיחות יורד ממנו לבד."
                : "עדכן זמני הפגישה:"}
            </p>
            <div className="flex gap-3 mb-3">
              <div className="flex-1">
                <label htmlFor={`start-upd-${reminder.id}`} className="text-xs text-slate-500 block mb-1">
                  התחלה
                </label>
                <input
                  id={`start-upd-${reminder.id}`}
                  type="time"
                  value={newStartTime}
                  onChange={e => setNewStartTime(e.target.value)}
                  className="w-full text-sm border border-slate-200 rounded-lg px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-blue-300"
                />
              </div>
              <div className="flex-1">
                <label htmlFor={`end-upd-${reminder.id}`} className="text-xs text-slate-500 block mb-1">
                  סיום
                </label>
                <input
                  id={`end-upd-${reminder.id}`}
                  type="time"
                  value={newEndTime}
                  onChange={e => setNewEndTime(e.target.value)}
                  className="w-full text-sm border border-slate-200 rounded-lg px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-blue-300"
                />
              </div>
            </div>
            {newStartTime && newEndTime && newEndTime <= newStartTime && (
              <p role="alert" className="text-xs text-red-500 mb-2">שעת הסיום חייבת להיות אחרי שעת ההתחלה</p>
            )}
            {detailsField}
            {offlineMode && (
              <div className="mb-3">
              <div className="flex items-center gap-1.5">
                <button
                  disabled={updating}
                  onClick={() => report("calls_only")}
                  className="text-xs font-medium px-2.5 py-1.5 rounded-lg border border-violet-200 bg-violet-50 text-violet-800 hover:bg-violet-100 transition-colors disabled:opacity-50"
                >
                  {callsCount > 0 ? `רק השיחות שזוהו (${minutesLabel(calls.seconds)})` : "רק שיחות"}
                </button>
                <span className="relative group">
                  <button
                    type="button"
                    aria-label={callsCount > 0 ? CALLS_ONLY_HINT : CALLS_PENDING_HINT}
                    className="w-4 h-4 rounded-full border border-slate-300 text-[10px] leading-none text-slate-500 flex items-center justify-center hover:bg-slate-100"
                  >
                    i
                  </button>
                  <span
                    role="tooltip"
                    className="invisible opacity-0 group-hover:visible group-hover:opacity-100 group-focus-within:visible group-focus-within:opacity-100 transition-opacity absolute bottom-full left-1/2 -translate-x-1/2 mb-1.5 w-56 rounded-lg bg-slate-800 text-white text-[11px] leading-snug px-2.5 py-2 shadow-lg z-10"
                  >
                    {callsCount > 0 ? CALLS_ONLY_HINT : CALLS_PENDING_HINT}
                  </span>
                </span>
              </div>
              {callsCount === 0 && (
                <p className="text-[11px] text-amber-700 mt-1.5 leading-snug">
                  טרם זוהו שיחות לפגישה הזו — הן עשויות להיקלט בהמשך. עד אז הפגישה תישאר בסטטוס "נקבעה".
                </p>
              )}
              </div>
            )}
            {errorLine}
            <div className="flex items-center justify-between">
              <button
                onClick={() => setView("main")}
                className="text-xs text-slate-400 hover:text-slate-600"
              >
                ← חזרה
              </button>
              <button
                disabled={!canSubmitTime || updating}
                onClick={handleUpdateTime}
                className="text-xs font-semibold px-3 py-1.5 rounded-lg bg-green-600 text-white hover:bg-green-700 disabled:opacity-40 transition-colors"
              >
                {offlineMode ? "שמור זמן עבודה" : "עדכן סטטוס פגישה לבוצעה"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
