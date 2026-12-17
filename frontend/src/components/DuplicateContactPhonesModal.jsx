import { useFocusTrap } from "../hooks/useFocusTrap";

// Asked before saving a card where one phone number is on several contacts
// (contactPhoneDuplicates.duplicatePhonesToConfirm). Never blocks: "שמור בכל זאת" saves as is.
export function DuplicateContactPhonesModal({ groups, onConfirm, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/30 backdrop-blur-sm" dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="duplicate-phones-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-4">
        <h2 id="duplicate-phones-title" className="text-base font-bold text-slate-800">
          אותו מספר טלפון אצל כמה אנשי קשר
        </h2>
        <div className="text-sm text-slate-700 flex flex-col gap-3">
          {groups.map(g => (
            <div key={g.phone} className="flex flex-col gap-1">
              <p>
                המספר <span dir="ltr" className="font-semibold">{g.phone}</span> שמור אצל:
              </p>
              <ul className="list-disc pr-5 flex flex-col gap-0.5">
                {g.people.map((p, i) => (
                  <li key={i}><span className="font-semibold">{p.name}</span> ({p.role})</li>
                ))}
              </ul>
              {g.differentNames ? (
                <p className="text-slate-600">
                  אם זה אותו אדם — כדאי לכתוב את השם בדיוק אותו דבר. אם אלה שני אנשים שחולקים טלפון
                  (למשל טלפון של המשרד) — אחרי כל שיחה מהמספר הזה תתבקשו לבחור עם מי דיברתם.
                </p>
              ) : (
                <p className="text-slate-600">זה אותו אדם בכמה תפקידים?</p>
              )}
            </div>
          ))}
        </div>
        <div className="flex gap-3 justify-center mt-1">
          <button type="button" onClick={onCancel}
            className="px-5 py-2 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors">
            חזור לתיקון
          </button>
          <button type="button" onClick={onConfirm}
            className="px-5 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold transition-colors">
            שמור בכל זאת
          </button>
        </div>
      </div>
    </div>
  );
}
