import { useFocusTrap } from "../hooks/useFocusTrap";
import AdvisorPendingPanel from "./AdvisorPendingPanel";

// The daily "יועץ מלווה טרם הוגדר" popup of owners and managers — opened by the Sidebar poll
// (advisor_pending_popup_due), which marks it shown first, so it opens once on any device.
export default function AdvisorPendingPopup({ onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="advisor-pending-title" onKeyDown={handleKeyDown} dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-4xl max-h-[85vh] overflow-y-auto flex flex-col gap-4">
        <div>
          <h2 id="advisor-pending-title" className="font-bold text-slate-900 text-lg">בתי ספר שהיועץ המלווה שלהם טרם הוגדר</h2>
          <p className="text-sm text-slate-500 mt-1">
            כל עוד לא הוגדר יועץ מלווה, בית הספר לא יקבל קישור לקביעת פגישה (משימות, סבבים ותיאום ישיר), כי הקישור מציג את היומן של היועץ.
            אפשר לבחור יועץ כאן — הוא יישמר בכרטיס בית הספר.
          </p>
        </div>
        <AdvisorPendingPanel onEmpty={onClose} />
        <div className="flex justify-end">
          <button type="button" onClick={onClose} className="btn-ghost text-sm px-4 py-2">אחר כך (נשאר בהתראות)</button>
        </div>
      </div>
    </div>
  );
}
