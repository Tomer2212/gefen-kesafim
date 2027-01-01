import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { onErrorPopup, sendErrorNote } from "../lib/errorReporter";

// "אופס..." — opened after the user SAW an error (lib/errorReporter.js; at most once per 10
// minutes). The technical details already reached support; here the user may add what they were
// doing, in a small box or a wide writing window, with files / pasted screenshots. "אל תציגו לי
// את החלון הזה יותר" turns it off for this user (notification_preferences.show_error_popup) —
// the automatic reports still go out. The text is backed up per report in localStorage.

const MAX_FILES = 5;
const MAX_BYTES = 10 * 1024 * 1024;
const ACCEPT = "image/*,.pdf,.txt,.csv,.xlsx,.xls,.docx";
const draftKey = (id) => `gefen_error_note_draft:${id}`;

function readDraft(id) {
  try { return localStorage.getItem(draftKey(id)) || ""; } catch { return ""; }
}

function writeDraft(id, text) {
  try {
    if (text) localStorage.setItem(draftKey(id), text);
    else localStorage.removeItem(draftKey(id));
  } catch { /* private window */ }
}

function fileSize(bytes) {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)}MB` : `${Math.max(1, Math.round(bytes / 1024))}KB`;
}

export default function ErrorReportPopup({ reportId, onClose }) {
  const [text, setText] = useState(() => readDraft(reportId));
  const [files, setFiles] = useState([]);
  const [wide, setWide] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);
  const [turningOff, setTurningOff] = useState(false);
  const textRef = useRef(null);
  const fileInputRef = useRef(null);
  // Esc closes only while nothing was typed — a long description is never lost to one key.
  const { ref, handleKeyDown } = useFocusTrap(() => { if (!text.trim() && !files.length) onClose(); });

  useEffect(() => { writeDraft(reportId, text); }, [reportId, text]);
  useEffect(() => { setTimeout(() => textRef.current?.focus(), 0); }, [wide]);
  const filesRef = useRef(files);
  filesRef.current = files;
  useEffect(() => () => filesRef.current.forEach(f => f.preview && URL.revokeObjectURL(f.preview)), []);

  // Small box: grows with the text up to a limit; the wide window fills its space instead.
  useEffect(() => {
    const el = textRef.current;
    if (!el || wide) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 320)}px`;
  }, [text, wide]);

  function addFiles(list) {
    setError("");
    const next = [...filesRef.current];
    for (const file of [...list].filter(Boolean)) {
      if (next.length >= MAX_FILES) { setError(`אפשר לצרף עד ${MAX_FILES} קבצים`); break; }
      const total = next.reduce((s, f) => s + f.file.size, 0) + file.size;
      if (total > MAX_BYTES) { setError("הקבצים גדולים מדי — עד 10MB ביחד"); break; }
      next.push({ file, preview: file.type.startsWith("image/") ? URL.createObjectURL(file) : null });
    }
    setFiles(next);
  }

  function onPaste(e) {
    const images = [...(e.clipboardData?.items || [])]
      .filter(i => i.kind === "file" && i.type.startsWith("image/"))
      .map((i, n) => {
        const f = i.getAsFile();
        return f && new File([f], `צילום-מסך-${files.length + n + 1}.png`, { type: f.type || "image/png" });
      })
      .filter(Boolean);
    if (images.length) {
      e.preventDefault();
      addFiles(images);
    }
  }

  function removeFile(index) {
    setFiles(prev => {
      const f = prev[index];
      if (f?.preview) URL.revokeObjectURL(f.preview);
      return prev.filter((_, i) => i !== index);
    });
  }

  async function submit() {
    if (!text.trim() && !files.length) return;
    setSending(true);
    setError("");
    try {
      await sendErrorNote(reportId, text.trim(), files.map(f => f.file));
      writeDraft(reportId, "");
      setDone(true);
    } catch (err) {
      setError(err.response?.data?.detail || "השליחה נכשלה — מה שכתבת נשמר, אפשר לנסות שוב");
    } finally {
      setSending(false);
    }
  }

  async function turnOff() {
    setTurningOff(true);
    try {
      await axios.patch("/schools/users/me/notification-preferences", { show_error_popup: false });
      onClose();
    } catch {
      setError("לא הצלחנו לשמור את הבחירה — נסו שוב");
      setTurningOff(false);
    }
  }

  const boxClass = wide
    ? "fixed inset-3 sm:inset-6 max-w-none flex flex-col"
    : "relative w-full max-w-lg max-h-[90vh] overflow-y-auto";

  return createPortal(
    <div data-error-popup="1" dir="rtl" className="fixed inset-0 z-[10000] flex items-center justify-center bg-slate-900/40 p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="error-report-title" onKeyDown={handleKeyDown}
           onPaste={onPaste}
           className={`${boxClass} rounded-2xl bg-white shadow-2xl p-5 gap-3`}>
        {done ? (
          <div className="flex flex-col items-center text-center gap-3 py-6">
            <span className="text-4xl" aria-hidden="true">💙</span>
            <h2 id="error-report-title" className="text-lg font-bold text-slate-800">תודה! הפרטים הגיעו לצוות התמיכה</h2>
            <p className="text-sm text-slate-600">נטפל בזה בהקדם, ונעדכן אותך בהתראות כשהתקלה תטופל.</p>
            <button type="button" onClick={onClose}
                    className="rounded-lg bg-blue-600 text-white font-semibold px-5 py-2 hover:bg-blue-700">סגור</button>
          </div>
        ) : confirmOff ? (
          <div className="flex flex-col gap-3">
            <h2 id="error-report-title" className="text-lg font-bold text-slate-800">לא להציג את החלון הזה יותר?</h2>
            <p className="text-sm text-slate-600 leading-relaxed">
              החלון לא יקפוץ לך יותר כשיש תקלה. <b>התקלות עדיין יגיעו אלינו אוטומטית</b>, כך שנמשיך לטפל בהן.
              <br />אפשר להחזיר אותו בכל רגע: התראות ← ⚙ התאמה אישית ← "חלון 'ספר לנו מה קרה' כשיש תקלה".
            </p>
            {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
            <div className="flex gap-2 justify-end">
              <button type="button" onClick={() => setConfirmOff(false)}
                      className="rounded-lg border border-slate-300 text-slate-700 px-4 py-2 hover:bg-slate-50">ביטול</button>
              <button type="button" onClick={turnOff} disabled={turningOff}
                      className="rounded-lg bg-slate-700 text-white font-semibold px-4 py-2 hover:bg-slate-800 disabled:opacity-50">
                {turningOff ? "שומר..." : "כן, לא להציג יותר"}
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 id="error-report-title" className="text-lg font-bold text-slate-800">אופס... נתקלנו בשגיאה</h2>
                <p className="text-sm text-slate-600 mt-1 leading-relaxed">
                  הפרטים הטכניים כבר הועברו לצוות התמיכה. נשמח אם תספר/י לנו מה ניסית לעשות ומה קרה בפועל —
                  זה יעזור לנו לטפל בזה מיד. אפשר גם לצרף צילומי מסך.
                </p>
              </div>
              <button type="button" onClick={() => setWide(w => !w)}
                      aria-label={wide ? "חזרה לחלון הקטן" : "פתח חלון כתיבה רחב"}
                      className="shrink-0 rounded-lg border border-slate-200 text-slate-600 text-xs font-semibold px-2.5 py-1.5 hover:bg-slate-50 whitespace-nowrap">
                {wide ? "↙ חזרה לחלון הקטן" : "⤢ חלון כתיבה רחב"}
              </button>
            </div>

            <div className={`flex flex-col gap-1 ${wide ? "flex-1 min-h-0" : ""}`}>
              <label htmlFor="error-report-text" className="text-sm font-semibold text-slate-700">מה ניסית לעשות ומה קרה?</label>
              {wide && (
                <p className="text-xs text-slate-500">כדאי לכתוב: מה ניסית לעשות? מה ציפית שיקרה? מה קרה בפועל? האם זה קרה גם קודם?</p>
              )}
              <textarea id="error-report-text" ref={textRef} value={text} onChange={e => setText(e.target.value)}
                        rows={wide ? undefined : 7}
                        placeholder="לדוגמה: ניסיתי להריץ בדיקה לבית הספר... לחצתי על ... ואז הופיעה הודעה ..."
                        className={`w-full rounded-xl border border-slate-300 p-3 text-sm leading-relaxed focus:outline-none focus:ring-2 focus:ring-blue-400 resize-none ${wide ? "flex-1 min-h-0 text-base" : ""}`} />
              <p className="text-xs text-slate-400">💡 אפשר להדביק צילום מסך עם Ctrl+V</p>
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex items-center gap-2 flex-wrap">
                <input ref={fileInputRef} id="error-report-files" type="file" multiple accept={ACCEPT} className="sr-only"
                       onChange={e => { addFiles(e.target.files); e.target.value = ""; }} />
                <label htmlFor="error-report-files"
                       className="cursor-pointer rounded-lg border border-slate-300 text-slate-700 text-sm px-3 py-1.5 hover:bg-slate-50">
                  📎 צרף קבצים
                </label>
                <span className="text-xs text-slate-400">עד {MAX_FILES} קבצים, 10MB ביחד</span>
              </div>
              {files.length > 0 && (
                <ul className="flex gap-2 flex-wrap" aria-label="קבצים מצורפים">
                  {files.map((f, i) => (
                    <li key={i} className="relative flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-1.5 pl-7 text-xs text-slate-700">
                      {f.preview
                        ? <img src={f.preview} alt="" className="w-12 h-12 object-cover rounded" />
                        : <span aria-hidden="true" className="text-lg">📄</span>}
                      <span className="max-w-[140px] truncate" title={f.file.name}>{f.file.name}</span>
                      <span className="text-slate-400">{fileSize(f.file.size)}</span>
                      <button type="button" onClick={() => removeFile(i)} aria-label={`הסר את ${f.file.name}`}
                              className="absolute left-1 top-1 w-5 h-5 rounded-full text-slate-400 hover:bg-slate-200 hover:text-slate-700">
                        <span aria-hidden="true">✕</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {error && <p role="alert" className="text-sm text-red-600">{error}</p>}

            <div className="flex items-center justify-between gap-3 flex-wrap pt-1">
              <button type="button" onClick={() => setConfirmOff(true)}
                      className="text-xs text-slate-500 underline hover:text-slate-700">
                אל תציגו לי את החלון הזה יותר
              </button>
              <div className="flex gap-2">
                <button type="button" onClick={onClose}
                        className="rounded-lg border border-slate-300 text-slate-700 px-4 py-2 hover:bg-slate-50">לא עכשיו</button>
                <button type="button" onClick={submit} disabled={sending || (!text.trim() && !files.length)}
                        className="rounded-lg bg-blue-600 text-white font-semibold px-5 py-2 hover:bg-blue-700 disabled:opacity-50">
                  {sending ? "שולח..." : "שלח"}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}

/** Mounted once in the app layout: opens the popup when lib/errorReporter.js asks for it. */
export function ErrorReportPopupHost() {
  const [reportId, setReportId] = useState(null);
  useEffect(() => onErrorPopup(({ reportId: id }) => setReportId(prev => prev || id)), []);
  if (!reportId) return null;
  return <ErrorReportPopup key={reportId} reportId={reportId} onClose={() => setReportId(null)} />;
}
