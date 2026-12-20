import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { useSearchParams } from "react-router-dom";
import DateField from "../DateField";
import { DeleteMeetingModal } from "../meetings/DeleteMeetingModal";
import { daysToDeadline } from "../personTasks/personTaskColumns";
import { localToday } from "../../lib/dailyDateRange";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// אזור אישי → ראשי → "פתקים": up to `limit` (20) notes at once — done ones count until deleted,
// so the list stays a working list and not an archive. Active notes in the user's order (drag, or
// Alt+↑/↓ on the handle), done ones below them. Every edit is saved explicitly (Enter / leaving the
// field) and a failed save keeps what was typed. ⏰ = one reminder per note: a bell notification at
// that time (backend personal_note_reminders.py, every 5 minutes — so it may come a few minutes late).

const INPUT_CLS = "w-full text-sm border border-slate-200 rounded-lg px-2 py-1 outline-none focus:border-blue-400 bg-white";

function shortDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}.${m}.${y.slice(-2)}`;
}

function errorText(e, fallback) {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return fallback;
}

const DRAFT_KEY = "personalNoteDraft";

function readDraft() {
  try {
    const v = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || "null");
    return { content: typeof v?.content === "string" ? v.content : "", due: typeof v?.due === "string" ? v.due : "" };
  } catch {
    return { content: "", due: "" };
  }
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

// "20.12.26 14:30" in the browser's (Israel) time.
function reminderLabel(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)}.${String(d.getFullYear()).slice(-2)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function NoteReminderDialog({ note, onSave, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const pending = note.remind_at && !note.reminded_at;
  const initial = pending ? new Date(note.remind_at) : null;
  const [day, setDay] = useState(initial ? `${initial.getFullYear()}-${pad2(initial.getMonth() + 1)}-${pad2(initial.getDate())}` : localToday());
  const [time, setTime] = useState(initial ? `${pad2(initial.getHours())}:${pad2(initial.getMinutes())}` : "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const when = day && time ? new Date(`${day}T${time}:00`) : null;
  const past = when && when.getTime() < Date.now();

  async function submit(remindAt) {
    setSaving(true);
    setError("");
    try {
      await onSave(remindAt);
      onClose();
    } catch (err) {
      setError(errorText(err, "שמירת התזכורת נכשלה — נסו שוב"));
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="note-reminder-title" onKeyDown={handleKeyDown} dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-sm flex flex-col gap-4">
        <div>
          <h2 id="note-reminder-title" className="font-bold text-slate-900 text-lg">תזכורת לפתק</h2>
          <p className="text-sm text-slate-600 mt-1 line-clamp-2" style={{ wordBreak: "break-word" }}>"{note.content}"</p>
        </div>
        {note.reminded_at && note.remind_at && (
          <p className="text-xs text-slate-500">תזכורת קודמת נשלחה ב-{reminderLabel(note.remind_at)}.</p>
        )}
        <div className="flex gap-3">
          <div className="flex-1">
            <label htmlFor="note-reminder-day" className="block text-xs font-medium text-slate-500 mb-1">תאריך</label>
            <DateField id="note-reminder-day" value={day} onChange={v => setDay(v || "")} className={INPUT_CLS} />
          </div>
          <div className="w-28">
            <label htmlFor="note-reminder-time" className="block text-xs font-medium text-slate-500 mb-1">שעה</label>
            <input id="note-reminder-time" type="time" value={time} onChange={e => setTime(e.target.value)} className={INPUT_CLS} />
          </div>
        </div>
        <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-2">
          התזכורת תגיע כהתראה בפעמון. היא עשויה להגיע באיחור של כמה דקות — קחו זאת בחשבון כשאתם בוחרים שעה.
        </p>
        {past && <p role="alert" className="text-xs text-red-600">המועד שנבחר כבר עבר — בחרו מועד עתידי</p>}
        {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
        <div className="flex flex-wrap gap-2">
          <button type="button" disabled={saving || !when || past} onClick={() => submit(when.toISOString())}
            className="btn-blue flex-1 text-sm px-4 py-2 disabled:opacity-50">
            {saving ? "שומר..." : pending ? "עדכן תזכורת" : "אישור"}
          </button>
          {pending && (
            <button type="button" disabled={saving} onClick={() => submit(null)}
              className="btn-ghost flex-1 text-sm px-4 py-2 text-red-600">מחק תזכורת</button>
          )}
          <button type="button" disabled={saving} onClick={onClose} className="btn-ghost flex-1 text-sm px-4 py-2">ביטול</button>
        </div>
      </div>
    </div>
  );
}

function NoteContent({ note, onSave }) {
  const [draft, setDraft] = useState(note.content);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const lastSaved = useRef(note.content);
  useEffect(() => {
    if (note.content !== lastSaved.current) { lastSaved.current = note.content; setDraft(note.content); }
  }, [note.content]);

  async function save() {
    const v = draft.trim();
    if (!v || v === lastSaved.current) { if (!v) setDraft(lastSaved.current); return; }
    setSaving(true);
    try {
      await onSave({ content: v });
      lastSaved.current = v;
      setFailed(false);
    } catch {
      setFailed(true); // keep the typed text
    } finally {
      setSaving(false);
    }
  }
  return (
    <div>
      <textarea
        aria-label="תוכן הפתק" rows={Math.min(4, Math.max(1, draft.split("\n").length))} value={draft}
        readOnly={!!note.done_at}
        onChange={e => setDraft(e.target.value)} onBlur={save}
        onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.currentTarget.blur(); } }}
        title="אפשר להגדיל או להקטין את התיבה בגרירת הפינה"
        className={`w-full text-sm bg-transparent rounded px-1 py-0.5 resize-y min-h-[1.75rem] outline-none focus:bg-white focus:ring-1 focus:ring-blue-300 ${note.done_at ? "line-through text-slate-400" : "text-slate-800"}`}
      />
      {saving && <span role="status" className="text-[11px] text-slate-400">שומר...</span>}
      {failed && <span role="alert" className="text-[11px] text-red-600">השמירה נכשלה — הטקסט נשמר כאן, נסו שוב</span>}
    </div>
  );
}

export default function PersonalNotesPanel() {
  const [notes, setNotes] = useState([]);
  const [limit, setLimit] = useState(20);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // The new note being typed is kept in this tab's storage, so it survives the panel moving to
  // another place on "ראשי" (which remounts it) and a page reload, until it is added.
  const [newContent, setNewContent] = useState(() => readDraft().content);
  const [newDue, setNewDue] = useState(() => readDraft().due);
  useEffect(() => {
    try {
      if (newContent || newDue) sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ content: newContent, due: newDue }));
      else sessionStorage.removeItem(DRAFT_KEY);
    } catch { /* private window / blocked storage */ }
  }, [newContent, newDue]);
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState("");
  const [rowError, setRowError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(null); // note | "done"
  const [reminderFor, setReminderFor] = useState(null); // the note whose ⏰ window is open
  const [dragId, setDragId] = useState(null);
  const [dropAt, setDropAt] = useState(null); // index in the active list the dragged note will take
  // ?note=<id> — opened from a reminder notification: the note is scrolled to and outlined.
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedNoteId = searchParams.get("note");
  const [highlightId, setHighlightId] = useState(null);
  useEffect(() => {
    if (!linkedNoteId || loading) return;
    setHighlightId(linkedNoteId);
    requestAnimationFrame(() => {
      document.querySelector(`[data-note-id="${CSS.escape(linkedNoteId)}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    });
    // Dropped from the address, so opening the same reminder again outlines it again.
    setSearchParams(prev => { const next = new URLSearchParams(prev); next.delete("note"); return next; }, { replace: true });
  }, [linkedNoteId, loading, setSearchParams]);
  useEffect(() => {
    if (!highlightId) return;
    const t = setTimeout(() => setHighlightId(null), 4000);
    return () => clearTimeout(t);
  }, [highlightId]);

  const active = notes.filter(n => !n.done_at);
  const done = notes.filter(n => n.done_at);
  const full = notes.length >= limit;

  function load() {
    setLoading(true);
    axios.get("/personal/notes")
      .then(r => { setNotes(r.data?.notes || []); setLimit(r.data?.limit || 20); setError(""); })
      .catch(() => setError("שגיאה בטעינת הפתקים"))
      .finally(() => setLoading(false));
  }
  useEffect(load, []);

  async function addNote(e) {
    e.preventDefault();
    if (!newContent.trim() || full) return;
    setAdding(true);
    setAddError("");
    try {
      const r = await axios.post("/personal/notes", { content: newContent, due_date: newDue || null });
      setNotes(prev => [r.data.note, ...prev]);
      setNewContent("");
      setNewDue("");
    } catch (err) {
      setAddError(errorText(err, "שמירת הפתק נכשלה — נסו שוב"));
      if (err.response?.status === 409) load();
    } finally {
      setAdding(false);
    }
  }

  async function patchNote(note, patch) {
    setRowError("");
    try {
      const r = await axios.patch(`/personal/notes/${note.id}`, patch);
      if ("done" in patch) load();
      else setNotes(prev => prev.map(n => (n.id === note.id ? r.data.note : n)));
    } catch (err) {
      setRowError(errorText(err, "השמירה נכשלה — נסו שוב"));
      throw err;
    }
  }

  async function doDelete() {
    const target = confirmDelete;
    setConfirmDelete(null);
    setRowError("");
    try {
      if (target === "done") await axios.delete("/personal/notes/done");
      else await axios.delete(`/personal/notes/${target.id}`);
      setNotes(prev => (target === "done" ? prev.filter(n => !n.done_at) : prev.filter(n => n.id !== target.id)));
    } catch {
      setRowError("המחיקה נכשלה — נסו שוב");
    }
  }

  async function saveOrder(ids) {
    const before = notes;
    const byId = Object.fromEntries(notes.map(n => [n.id, n]));
    setNotes([...ids.map(id => byId[id]), ...done]);
    try {
      const r = await axios.put("/personal/notes/order", { ids });
      setNotes(r.data.notes || []);
    } catch {
      setNotes(before);
      setRowError("שמירת הסדר נכשלה — נסו שוב");
    }
  }

  function moveTo(fromIndex, toIndex) {
    const ids = active.map(n => n.id);
    const [moved] = ids.splice(fromIndex, 1);
    ids.splice(toIndex > fromIndex ? toIndex - 1 : toIndex, 0, moved);
    if (ids.join() !== active.map(n => n.id).join()) saveOrder(ids);
  }

  function onRowDragOver(e, index) {
    if (!dragId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const rect = e.currentTarget.getBoundingClientRect();
    setDropAt(e.clientY < rect.top + rect.height / 2 ? index : index + 1);
  }
  function onDrop(e) {
    e.preventDefault();
    const from = active.findIndex(n => n.id === dragId);
    if (from >= 0 && dropAt !== null) moveTo(from, dropAt);
    setDragId(null);
    setDropAt(null);
  }

  function renderRow(note, index) {
    const isDone = !!note.done_at;
    const days = isDone ? null : daysToDeadline(note);
    const overdue = !isDone && note.due_date && note.due_date < localToday();
    const lineAbove = !isDone && dragId && dropAt === index;
    const lineBelow = !isDone && dragId && dropAt === active.length && index === active.length - 1;
    return (
      <tr key={note.id} data-note-id={note.id}
        onDragOver={isDone ? undefined : e => onRowDragOver(e, index)}
        onDrop={isDone ? undefined : onDrop}
        className={`border-b border-slate-100 align-top ${dragId === note.id ? "opacity-30" : ""} ${isDone ? "bg-slate-50/60" : ""} ${highlightId === note.id ? "outline outline-2 outline-blue-500 bg-blue-50/70" : ""}`}
        style={{
          boxShadow: lineAbove ? "inset 0 4px 0 0 #3b82f6" : lineBelow ? "inset 0 -4px 0 0 #3b82f6" : undefined,
        }}>
        <td className="px-1 py-1.5 w-6 text-center">
          {!isDone && (
            <button type="button" draggable aria-label={`גרור כדי לשנות את מיקום הפתק (או Alt + חצים)`}
              title="גררו כדי לשנות את הסדר"
              onDragStart={e => { setDragId(note.id); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("application/x-personal-note", note.id); }}
              onDragEnd={() => { setDragId(null); setDropAt(null); }}
              onKeyDown={e => {
                if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
                e.preventDefault();
                if (e.key === "ArrowUp" && index > 0) moveTo(index, index - 1);
                if (e.key === "ArrowDown" && index < active.length - 1) moveTo(index, index + 2);
              }}
              className="cursor-grab active:cursor-grabbing text-slate-400 hover:text-slate-700 px-0.5">
              <svg aria-hidden="true" width="10" height="16" viewBox="0 0 10 16" fill="currentColor">
                <circle cx="2" cy="3" r="1.4" /><circle cx="8" cy="3" r="1.4" /><circle cx="2" cy="8" r="1.4" />
                <circle cx="8" cy="8" r="1.4" /><circle cx="2" cy="13" r="1.4" /><circle cx="8" cy="13" r="1.4" />
              </svg>
            </button>
          )}
        </td>
        <td className="px-1 py-1.5 w-7 text-center">
          <input type="checkbox" checked={isDone} aria-label={isDone ? "סמן כלא בוצע" : "סמן כבוצע"}
            onChange={() => patchNote(note, { done: !isDone }).catch(() => {})}
            className="w-4 h-4 accent-green-600 cursor-pointer mt-1" />
        </td>
        <td className="px-1 py-1.5 text-xs text-slate-500 whitespace-nowrap">{shortDate(note.created_at)}</td>
        <td className="px-1 py-1.5 min-w-[10rem]"><NoteContent note={note} onSave={patch => patchNote(note, patch)} /></td>
        <td className="px-1 py-1.5 w-32">
          {isDone ? (
            <span className="text-xs text-slate-400">{note.due_date ? shortDate(note.due_date) : "—"}</span>
          ) : (
            <DateField id={`note-due-${note.id}`} value={note.due_date || ""} aria-label="תאריך יעד"
              onChange={v => patchNote(note, { due_date: v || null }).catch(() => {})}
              className={INPUT_CLS + " text-xs"} />
          )}
        </td>
        <td className={`px-1 py-1.5 text-center text-sm ${overdue ? "text-red-600 font-semibold" : "text-slate-700"}`}>
          {isDone ? <span className="text-xs text-green-700">בוצע</span> : days === null ? "—" : days}
        </td>
        <td className="px-1 py-1.5 w-8 text-center">
          {!isDone && (() => {
            const pending = note.remind_at && !note.reminded_at;
            const label = pending ? `תזכורת ב-${reminderLabel(note.remind_at)} — לחצו לעריכה או מחיקה` : "קבע תזכורת לפתק";
            return (
              <button type="button" onClick={() => setReminderFor(note)} aria-label={label} title={label}
                className={`p-1 rounded ${pending ? "text-blue-600 hover:text-blue-800" : "text-slate-400 hover:text-blue-600"}`}>
                <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="13" r="8" /><path d="M12 9v4l2.5 2" /><path d="M5 3 2 6M19 3l3 3" />
                </svg>
              </button>
            );
          })()}
        </td>
        <td className="px-1 py-1.5 w-8 text-center">
          <button type="button" onClick={() => setConfirmDelete(note)} aria-label="מחק פתק" title="מחק פתק"
            className="text-slate-400 hover:text-red-600 p-1 rounded">
            <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6M14 11v6" /><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
            </svg>
          </button>
        </td>
      </tr>
    );
  }

  return (
    <div dir="rtl" className="flex flex-col gap-2 min-h-full">

      <form onSubmit={addNote} className="flex flex-wrap items-end gap-2">
        <div className="flex-1 min-w-[12rem]">
          <label htmlFor="new-note-content" className="block text-xs font-medium text-slate-500 mb-1">פתק חדש</label>
          <input id="new-note-content" type="text" value={newContent} maxLength={2000} disabled={full}
            onChange={e => setNewContent(e.target.value)} placeholder="מה צריך לעשות?" className={INPUT_CLS} />
        </div>
        <div className="w-36">
          <label htmlFor="new-note-due" className="block text-xs font-medium text-slate-500 mb-1">תאריך יעד (רשות)</label>
          <DateField id="new-note-due" value={newDue} onChange={v => setNewDue(v || "")} className={INPUT_CLS} />
        </div>
        <button type="submit" disabled={full || adding || !newContent.trim()}
          title={full ? `הגעתם ל-${limit} פתקים — מחקו פתק כדי להוסיף חדש` : undefined}
          className="btn-blue text-sm px-3 py-1.5 rounded-lg disabled:opacity-50 disabled:cursor-not-allowed">
          {adding ? "מוסיף..." : "+ הוסף"}
        </button>
      </form>
      {addError && <p role="alert" className="text-xs text-red-600">{addError}</p>}
      {rowError && <p role="alert" className="text-xs text-red-600">{rowError}</p>}

      {loading ? (
        <div role="status" aria-label="טוען פתקים" className="text-sm text-slate-400">טוען...</div>
      ) : error ? (
        <p role="alert" className="text-sm text-red-600">{error}</p>
      ) : notes.length === 0 ? (
        <p className="text-sm text-slate-400 text-center py-6">אין פתקים. כתבו למעלה משהו שצריך לזכור לעשות.</p>
      ) : (
        <table className="w-full text-right border-collapse">
          <thead>
            <tr className="text-xs text-slate-500 border-b border-slate-200">
              <th scope="col" className="w-6"><span className="sr-only">גרירה</span></th>
              <th scope="col" className="w-7 font-medium px-1">בוצע</th>
              <th scope="col" className="font-medium px-1">תאריך</th>
              <th scope="col" className="font-medium px-1">תוכן</th>
              <th scope="col" className="font-medium px-1">תאריך יעד</th>
              <th scope="col" className="font-medium px-1 text-center">ימים לדדליין</th>
              <th scope="col" className="w-8"><span className="sr-only">תזכורת</span></th>
              <th scope="col" className="w-8"><span className="sr-only">מחיקה</span></th>
            </tr>
          </thead>
          <tbody onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget)) setDropAt(null); }}>
            {active.map((n, i) => renderRow(n, i))}
          </tbody>
          {done.length > 0 && (
            <tbody>
              <tr>
                <td colSpan={8} className="pt-3 pb-1">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-500">בוצעו ({done.length})</span>
                    <button type="button" onClick={() => setConfirmDelete("done")} className="text-xs text-red-600 hover:underline">
                      מחק פתקים שבוצעו
                    </button>
                  </div>
                </td>
              </tr>
              {done.map((n, i) => renderRow(n, i))}
            </tbody>
          )}
        </table>
      )}

      {/* Always at the bottom of the panel, as a quiet note (red text only once the list is full). */}
      <p role="note" className={`mt-auto pt-2 border-t border-slate-200 text-xs ${full ? "text-red-700" : "text-slate-500"}`}>
        ניתן לשמור עד {limit} פתקים בו-זמנית (כרגע: {notes.length}/{limit}). פתק שהושלם או מיותר — מחקו אותו כדי לפנות מקום.
      </p>

      {reminderFor && (
        <NoteReminderDialog note={reminderFor} onClose={() => setReminderFor(null)}
          onSave={remindAt => patchNote(reminderFor, { remind_at: remindAt })} />
      )}

      {confirmDelete && (
        <DeleteMeetingModal
          titleText={confirmDelete === "done" ? "מחיקת הפתקים שבוצעו" : "מחיקת פתק"}
          confirmText={confirmDelete === "done"
            ? `${done.length} הפתקים שסומנו כבוצעו יימחקו לצמיתות ולא ניתן יהיה לשחזר אותם.`
            : confirmDelete.remind_at && !confirmDelete.reminded_at
              ? "הפתק והתזכורת שלו יימחקו לצמיתות ולא ניתן יהיה לשחזר אותם."
              : "הפתק יימחק לצמיתות ולא ניתן יהיה לשחזר אותו."}
          onConfirm={doDelete}
          onCancel={() => setConfirmDelete(null)}
        />
      )}
    </div>
  );
}
