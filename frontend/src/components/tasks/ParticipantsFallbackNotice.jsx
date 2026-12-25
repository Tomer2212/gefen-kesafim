import { useFocusTrap } from "../../hooks/useFocusTrap";
import { ParticipantsFallbackList } from "./participantsFallback";

// Before creating a meeting task whose participants are "לפי המשתתפים הקבועים בכרטיס בית הספר":
// which schools have nothing set for a meeting type and will get "עדיפות 2" instead
// (/tasks/meetings/check → participants_fallback). Information only — never blocks.
export default function ParticipantsFallbackNotice({ result, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="participants-fallback-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg max-h-[80vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="participants-fallback-title" className="font-bold text-slate-800">מי יוזמן לפגישות</h2>
          <p className="text-sm text-slate-600 mt-1">
            {result.participants_from_card > 0 && <>ב-{result.participants_from_card} בתי ספר יוזמנו המשתתפים הקבועים מהכרטיס. </>}
            לבתי הספר שברשימה לא הוגדרו משתתפים קבועים, לכן יוזמנו לפי עדיפות 2.
            אפשר להגדיר משתתפים קבועים בכרטיס בית הספר, בתוכנית העבודה.
          </p>
        </div>
        <div className="flex-1 overflow-y-auto px-6 py-3">
          <ParticipantsFallbackList groups={result.participants_fallback} />
        </div>
        <div className="flex justify-end gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onCancel} className="text-sm px-4 py-2 rounded-xl text-slate-500 hover:bg-slate-50">חזרה</button>
          <button type="button" onClick={onConfirm} className="btn-blue text-sm px-5 py-2">המשך ליצירת המשימה</button>
        </div>
      </div>
    </div>
  );
}
