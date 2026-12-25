import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import AttendanceMissingPanel from "./AttendanceMissingPanel";
import { HEBREW_MONTHS, monthKeyLabel } from "./attendanceConstants";

// The daily "שעון נוכחות" reminder (backend attendance_reminders.py), opened by the Sidebar poll
// when the day's alert hasn't been shown yet (the poll marks it shown, so it opens once).
// "אל תזכירו לי יותר" turns it off for this user only (notify_attendance_reminder = false); it is
// turned back on in the "שעון נוכחות" tab or התראות → "התאמה אישית" — the confirmation says where.
export default function AttendanceMissingPopup({ month = null, onClose, onTurnedOff }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [remaining, setRemaining] = useState(null);
  const [info, setInfo] = useState(null); // {month, final} from the server
  const [askOff, setAskOff] = useState(false);
  const [turningOff, setTurningOff] = useState(false);
  const [offError, setOffError] = useState("");
  const cancelOffRef = useRef(null);
  const done = remaining === 0;

  useEffect(() => { if (askOff) cancelOffRef.current?.focus(); }, [askOff]);

  async function turnOff() {
    setTurningOff(true);
    setOffError("");
    try {
      await axios.patch("/schools/users/me/notification-preferences", { notify_attendance_reminder: false });
      // Also drops another month's popup queued behind this one.
      (onTurnedOff || onClose)();
    } catch {
      setOffError("הכיבוי נכשל — נסו שוב.");
      setTurningOff(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="attendance-missing-title" onKeyDown={handleKeyDown} dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-5xl max-h-[90vh] overflow-y-auto flex flex-col gap-4">
        <div>
          <h2 id="attendance-missing-title" className="font-bold text-slate-900 text-lg">
            {info?.final
              ? `תזכורת אחרונה: ימים בשעון הנוכחות של ${monthKeyLabel(info.month, HEBREW_MONTHS)} שלא מולאו`
              : "ימים בשעון הנוכחות שטרם מולאו"}
          </h2>
          <p className="text-sm text-slate-500 mt-1">
            {info?.final
              ? "אלה ימי העבודה של החודש שעבר שלא מולאו. אפשר למלא אותם כאן, בדיוק כמו בטאב \"שעון נוכחות\" — כל שינוי נשמר מיד."
              : "אלה ימי העבודה של החודש שעברו ועוד לא מולאו. אפשר למלא אותם כאן, בדיוק כמו בטאב \"שעון נוכחות\" — כל שינוי נשמר מיד."}
          </p>
        </div>
        <AttendanceMissingPanel month={month} onEmpty={onClose} onRemainingChange={setRemaining} onLoaded={setInfo} />

        {askOff ? (
          <div role="alertdialog" aria-labelledby="attendance-off-title" aria-describedby="attendance-off-text"
            className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 flex flex-col gap-2">
            <p id="attendance-off-title" className="text-sm font-semibold text-slate-800">לכבות את התזכורת היומית לשעון הנוכחות — רק עבורך?</p>
            <p id="attendance-off-text" className="text-sm text-slate-700">
              החלונית הזו לא תקפוץ לך יותר, גם לא התזכורת האחרונה של סוף החודש. אפשר להדליק אותה שוב בכל רגע:
              באזור האישי ← טאב "שעון נוכחות", או בעמוד ההתראות ← "התאמה אישית".
            </p>
            {offError && <p role="alert" className="text-sm text-red-600">{offError}</p>}
            <div className="flex gap-2">
              <button type="button" ref={cancelOffRef} onClick={() => setAskOff(false)} disabled={turningOff}
                className="btn-ghost text-sm px-4 py-1.5">ביטול</button>
              <button type="button" onClick={turnOff} disabled={turningOff}
                className="text-sm px-4 py-1.5 rounded-xl bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                {turningOff ? "מכבה..." : "כן, לכבות עבורי"}
              </button>
            </div>
          </div>
        ) : (
          <div className="flex items-center justify-between gap-2">
            <button type="button" onClick={() => setAskOff(true)} className="text-xs text-slate-500 hover:text-slate-700 underline">
              אל תזכירו לי יותר
            </button>
            {done ? (
              <button type="button" onClick={onClose} className="btn-blue text-sm px-4 py-2">סיימתי</button>
            ) : (
              <button type="button" onClick={onClose} className="btn-ghost text-sm px-4 py-2">אחר כך (נשאר בהתראות)</button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
