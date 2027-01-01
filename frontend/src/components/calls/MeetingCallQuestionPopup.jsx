import { useState } from "react";
import axios from "axios";
import { useMeetingReminders } from "../../context/MeetingRemindersContext";

function fmtDuration(sec) {
  const s = Math.max(0, Math.round(sec || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function fmtDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const p = n => String(n).padStart(2, "0");
  return `${p(d.getDate())}/${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function candidateLabel(c) {
  const who = (c.advisor_names || []).join(", ") || "יועץ אחר";
  const hours = c.start_time && c.end_time ? ` (${c.start_time.slice(0, 5)}–${c.end_time.slice(0, 5)})` : "";
  return `${who}${hours}`;
}

/**
 * "השיחה שלך קשורה לפגישה של X?" (meeting_call_questions) — the question itself + its answer
 * buttons. Shared by the popup and the bell row. `onAnswered(question, text)` after a save.
 */
export function MeetingCallQuestionBody({ question, onAnswered, onLater }) {
  const { dismiss } = useMeetingReminders();
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState("");
  const cands = question.candidates || [];
  const school = question.school_name || "המוסד";
  const contact = question.contact_name
    ? `${question.contact_name}${question.contact_role ? ` (${question.contact_role})` : ""}`
    : "איש קשר";

  // applyToDay ("no" only): the person's other calls with this school today get the same answer.
  async function answer(meetingId, applyToDay = false) {
    setBusy(meetingId || (applyToDay ? "day" : "no"));
    setError("");
    try {
      const res = await axios.post(`/schools/meetings/call-questions/${question.id}/answer`,
        { meeting_id: meetingId, apply_to_day: applyToDay });
      // Popups of the calls this answer also closed.
      for (const id of res.data?.closed_question_ids || []) dismiss(`meeting-call-q-${id}`);
      onAnswered?.(res.data?.question, meetingId ? "השיחה צורפה לפגישה"
        : applyToDay ? `סומן — השיחות שלך עם ${school} היום לא ייכנסו לפגישה` : "השיחה לא תיכנס לפגישה");
    } catch (err) {
      setError(err.response?.data?.detail || "שגיאה בשמירת התשובה — נסה שוב");
      setBusy(null);
    }
  }

  if (!cands.length) {
    return <p className="text-sm text-slate-600">הפגישה של אותו יום כבר לא פעילה — אין צורך לענות.</p>;
  }

  return (
    <div>
      <p className="text-sm text-slate-700 mb-1">
        זיהינו שדיברת עם <span className="font-semibold">{contact}</span> מ{school}.
      </p>
      <p className="text-xs text-slate-500 mb-2">
        {fmtDateTime(question.call_time)} · משך {fmtDuration(question.duration_seconds)}
      </p>
      <p className="text-sm text-slate-700 mb-3">
        באותו יום יש {cands.length === 1 ? `פגישה של ${candidateLabel(cands[0])}` : "כמה פגישות של יועצים אחרים"} עם {school}.
        {" "}האם השיחה שלך קשורה {cands.length === 1 ? "לפגישה הזו" : "לאחת מהן"}?
      </p>
      {error && <p role="alert" className="text-xs text-red-500 mb-2">{error}</p>}
      <div className="flex flex-col gap-1.5">
        {cands.map(c => (
          <button
            key={c.meeting_id}
            disabled={busy !== null}
            onClick={() => answer(c.meeting_id)}
            className="text-sm font-medium px-3 py-2 rounded-lg border border-indigo-200 bg-indigo-50 text-indigo-800 hover:bg-indigo-100 transition-colors disabled:opacity-50 text-right"
          >
            {busy === c.meeting_id ? "שומר..." : (cands.length === 1
              ? "כן, השיחה קשורה לפגישה"
              : `כן, לפגישה של ${candidateLabel(c)}`)}
          </button>
        ))}
        <button
          disabled={busy !== null}
          onClick={() => answer(null)}
          className="text-sm font-medium px-3 py-2 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 transition-colors disabled:opacity-50 text-right"
        >
          {busy === "no" ? "שומר..." : (cands.length === 1 ? "לא, אין קשר לפגישה הזו" : "לא, אין קשר לאף אחת מהן")}
        </button>
        <button
          disabled={busy !== null}
          onClick={() => answer(null, true)}
          className="text-sm font-medium px-3 py-2 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 transition-colors disabled:opacity-50 text-right"
        >
          {busy === "day" ? "שומר..." : `לא, וגם לא השיחות הבאות שלי עם ${school} היום`}
        </button>
        {onLater && (
          <button
            disabled={busy !== null}
            onClick={onLater}
            className="text-xs font-medium px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 transition-colors disabled:opacity-50"
          >
            אחר כך (נשאר בהתראות)
          </button>
        )}
      </div>
    </div>
  );
}

/** Small bottom-left card, like AmbiguousCallPopup. "אחר כך" hides it for this session only. */
export default function MeetingCallQuestionPopup({ reminder, onDismiss, onSuccess }) {
  const titleId = `meeting-call-q-title-${reminder.id}`;
  return (
    <div
      role="dialog"
      aria-modal="false"
      aria-labelledby={titleId}
      dir="rtl"
      className="bg-white border border-slate-200 rounded-xl shadow-2xl w-80 max-w-[calc(100vw-2rem)] overflow-hidden"
    >
      <div className="bg-indigo-50 border-b border-indigo-100 px-4 py-2.5 flex items-center gap-2">
        <span className="text-base" aria-hidden="true">📞</span>
        <h3 id={titleId} className="text-sm font-bold text-indigo-800 flex-1">
          שיחה עם {reminder.school_name || "המוסד"} ביום של פגישה
        </h3>
        <button aria-label="סגור" onClick={onDismiss} className="text-indigo-600 hover:text-indigo-800 p-0.5 rounded">
          <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
            <path d="M12 2L2 12M2 2L12 12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </button>
      </div>
      <div className="px-4 py-3">
        <MeetingCallQuestionBody
          question={reminder}
          onAnswered={(_q, text) => { onSuccess?.(text); onDismiss(); }}
          onLater={onDismiss}
        />
      </div>
    </div>
  );
}
