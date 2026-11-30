import { useFocusTrap } from "../../hooks/useFocusTrap";
import { resolveMeetingCoordinatorForSlot } from "../meetings/meetingCoordinatorSlots";
import { SEPARATE_KEY } from "../../constants/meetingPlan";

// The גפן / שוטף slot pairs a combined meeting compares (a six-year school: per division).
const SLOT_PAIRS = [["gefen", "current"], ["gefen_tichon", "current_tichon"], ["gefen_beinayim", "current_beinayim"]];

// Whether the card names different people as its גפן and שוטף meeting coordinators — the same
// test as the backend's _same_coordinator (by email; a coordinator without an email isn't compared).
export function gefenCurrentCoordinatorsDiffer(school) {
  return SLOT_PAIRS.some(([g, c]) => {
    const email = slot => (resolveMeetingCoordinatorForSlot(school, slot)?.email || "").trim().toLowerCase();
    return email(g) && email(c) && email(g) !== email(c);
  });
}

// Asked when a save makes a גפן+שוטף school's coordinators different (or a new school starts that
// way) and its work plan doesn't say yet that the meetings are booked separately.
export function shouldAskSeparateMeetings({ before, after, serviceType, plan }) {
  return serviceType === "gefen_current" && !plan?.[SEPARATE_KEY]
    && gefenCurrentCoordinatorsDiffer(after) && !(before && gefenCurrentCoordinatorsDiffer(before));
}

// "פגישה אחת או נפרדות?" — the answer is the work plan's "פגישות גפן ושוטף נקבעות בנפרד".
export default function GefenCurrentCoordinatorsPrompt({ onSeparate, onCombined, onOpenPlan, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="gefen-current-prompt-title"
        aria-describedby="gefen-current-prompt-text" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-md flex flex-col">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="gefen-current-prompt-title" className="font-bold text-slate-800">פגישה אחת או פגישות נפרדות?</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>
        <div id="gefen-current-prompt-text" className="px-6 py-4 space-y-2 text-sm text-slate-700">
          <p>בחרתם אחראי/ת תיאום פגישות שונה לגפן ולשוטף.</p>
          <p>
            האם בית הספר צריך <b>פגישה אחת משותפת</b> לגפן ולשוטף, או <b>פגישות נפרדות</b>?
            בפגישות נפרדות, כל אחראי/ת תיאום יקבל/תקבל בקשה לקבוע את הפגישה שלו/ה.
          </p>
          <p className="text-xs text-slate-500">התשובה נשמרת ב"תוכנית העבודה" של בית הספר, ואפשר לשנות אותה שם בכל זמן.</p>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onOpenPlan} className="text-sm px-3 py-2 rounded-xl font-medium text-blue-700 hover:bg-blue-50">
            פתח את תוכנית העבודה
          </button>
          <div className="flex gap-2">
            <button type="button" onClick={onCombined}
              className="text-sm px-4 py-2 rounded-xl font-medium border border-slate-300 text-slate-700 hover:bg-slate-50">
              פגישה אחת משותפת
            </button>
            <button type="button" onClick={onSeparate}
              className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700">
              פגישות נפרדות
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
