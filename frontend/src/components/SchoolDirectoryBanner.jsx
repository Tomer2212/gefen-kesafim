import { useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";

// School card strip for the national directory ("מאגר בתי ספר"):
// - a 'directory' copy (not in the client list): "מהמאגר – לא ברשימת הלקוחות" + "הוסף לרשימת הלקוחות",
//   which opens the card's onboarding mode (fill the mandatory fields, then add) — anyone allowed
//   to add schools; hidden while that mode is open (its own panel takes over).
// - a client linked to the directory: "החזר למאגר" (hides it from lists; history stays) — manager+.
// The server enforces both permissions too.
export default function SchoolDirectoryBanner({ school, role, canAddSchool, onboarding, onStartOnboarding, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [impact, setImpact] = useState(null); // null = loading; {failed: true} = couldn't check
  const canManage = role === "owner" || role === "manager";
  if (!school || onboarding) return null;
  const isCopy = school.status === "directory";
  if (!isCopy && !(canManage && school.directory_linked && school.status === "active")) return null;

  async function openConfirm() {
    setError("");
    setImpact(null);
    setConfirmOpen(true);
    try {
      const { data } = await axios.get(`/directory/client-list/${school.id}/return-impact`);
      setImpact(data);
    } catch {
      setImpact({ failed: true });
    }
  }

  async function returnToDirectory() {
    setConfirmOpen(false);
    setBusy(true);
    setError("");
    try {
      await axios.post(`/directory/client-list/${school.id}`, { action: "return" });
      onChanged({ status: "directory" });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError((typeof detail === "string" ? detail : detail?.message) || "הפעולה נכשלה. נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  if (!isCopy) {
    return (
      <div className="mb-4 flex items-center justify-end gap-3">
        {error && <span role="alert" className="text-sm text-red-600">{error}</span>}
        <button type="button" disabled={busy} onClick={openConfirm}
          className="text-xs text-slate-500 hover:text-slate-800 hover:underline disabled:opacity-50">
          החזר למאגר
        </button>
        {confirmOpen && (
          <ReturnToDirectoryDialog schoolName={school.name} impact={impact}
            onCancel={() => setConfirmOpen(false)} onConfirm={returnToDirectory} />
        )}
      </div>
    );
  }

  return (
    <div className="mb-5 rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
      <div>
        <p className="text-sm font-semibold text-blue-900">בית ספר מהמאגר – לא ברשימת הלקוחות</p>
        <p className="text-xs text-blue-800/80">הכרטיס הזה פרטי לארגון שלכם. הוא לא מופיע בלוח הבית, במשימות ובסבבים.</p>
      </div>
      {canAddSchool && (
        <button type="button" onClick={onStartOnboarding}
          className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700">
          הוסף לרשימת הלקוחות
        </button>
      )}
    </div>
  );
}

// "החזר למאגר" confirmation: says what the move leaves behind (future meetings keep their
// reminders, an access restriction is cleared) and how to bring the school back.
function ReturnToDirectoryDialog({ schoolName, impact, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const meetings = impact?.future_meetings || 0;
  return createPortal(
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="return-dir-title" aria-describedby="return-dir-desc"
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        className="bg-white rounded-2xl shadow-xl p-6 w-[460px] max-w-[calc(100vw-32px)] flex flex-col gap-4">
        <h2 id="return-dir-title" className="text-base font-bold text-slate-800">
          להחזיר את "{schoolName}" למאגר?
        </h2>
        <div id="return-dir-desc" className="flex flex-col gap-3 text-sm text-slate-700 leading-relaxed">
          <p>
            בית הספר ייעלם ממסך הבית, מניהול בתי ספר, מהמשימות, מהסבבים ומהגבייה.
            <strong> שום דבר לא נמחק</strong> — הפגישות, הבדיקות, ההערות ואנשי הקשר נשארים בכרטיס.
          </p>
          {impact === null && (
            <p role="status" aria-label="בודק פגישות וקישורים פתוחים" className="text-slate-500">בודק פגישות וקישורים פתוחים…</p>
          )}
          {impact?.failed && (
            <p className="text-amber-700">לא הצלחנו לבדוק אם יש לבית הספר פגישות עתידיות או קישורים פתוחים.</p>
          )}
          {impact && !impact.failed && impact.open_links == null && (
            <p className="text-amber-700">לא הצלחנו לבדוק אם נשלחו לבית הספר קישורים פתוחים לקביעת פגישה. אם יש כאלה, הם ייסגרו.</p>
          )}
          {meetings > 0 && (
            <p className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-red-800">
              {meetings === 1 ? "לבית הספר יש פגישה עתידית אחת. היא תישאר מתוזמנת והתזכורת תמשיך לצאת."
                : `לבית הספר יש ${meetings} פגישות עתידיות. הן יישארו מתוזמנות והתזכורות ימשיכו לצאת.`}
              {" "}אם הוא כבר לא לקוח, בטלו אותן קודם.
            </p>
          )}
          {impact?.open_links > 0 && (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-amber-900">
              {impact.open_links === 1
                ? "לבית הספר נשלח קישור לקביעת פגישה שעדיין פתוח. הקישור ייסגר, ומי שילחץ עליו יראה שאין צורך לקבוע דרכו פגישה."
                : `לבית הספר נשלחו ${impact.open_links} קישורים לקביעת פגישה שעדיין פתוחים. הקישורים ייסגרו, ומי שילחץ עליהם יראה שאין צורך לקבוע דרכם פגישה.`}
              {" "}אם תחזירו את בית הספר לרשימת הלקוחות, הם לא ייפתחו שוב — צריך לשלוח בקשה חדשה מהמשימה.
            </p>
          )}
          {impact?.restricted_access && (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-amber-900">
              {impact.restricted_names?.length
                ? <>כרגע רק <strong>{impact.restricted_names.join(", ")}</strong> יכולים לפתוח את הכרטיס.</>
                : "כרגע הגישה לכרטיס מוגבלת למשתמשים מסוימים."}
              {" "}אחרי ההחזרה כל משתמשי הארגון יוכלו לפתוח אותו, וההגבלה לא תחזור לבד.
            </p>
          )}
          <p className="text-slate-600">
            כדי להחזיר אותו לרשימת הלקוחות: בכרטיס לוחצים "הוסף לרשימת הלקוחות" וממלאים שוב סטטוס לקוח, סוג שירות ויועצים מלווים.
          </p>
        </div>
        <div className="flex gap-3 justify-end mt-1">
          <button type="button" onClick={onCancel} autoFocus
            className="px-5 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold">
            ביטול
          </button>
          <button type="button" onClick={onConfirm} disabled={impact === null}
            className="px-5 py-2 rounded-full bg-red-600 hover:bg-red-700 text-white text-sm font-semibold disabled:opacity-50 disabled:cursor-wait">
            החזר למאגר
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
