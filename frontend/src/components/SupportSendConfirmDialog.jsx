import { useState } from "react";
import { createRoot } from "react-dom/client";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { getConfirmedCategories } from "../lib/supportMode";

// Superadmin support mode: the server stops an action that may send something real outside the
// system (409 support_confirm_send) BEFORE it runs, and main.jsx asks here.
const CATEGORY_TEXT = {
  school_messages: "מייל או הודעה לבית ספר או לאנשי הקשר שלו",
  advisor_calendars: "עדכון ביומן Outlook של יועץ בארגון (אירוע חדש, שינוי או ביטול)",
  user_invites: "מייל הזמנה למשתמש בארגון",
};

function Dialog({ categories, onAnswer }) {
  const [done, setDone] = useState(false);
  const answer = (value) => { if (!done) { setDone(true); onAnswer(value); } };
  const { ref, handleKeyDown } = useFocusTrap(() => answer(null));
  return (
    <div dir="rtl" className="fixed inset-0 z-[10001] bg-black/40 flex items-center justify-center p-4"
         onMouseDown={e => { if (e.target === e.currentTarget) answer(null); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="support-send-title"
           aria-describedby="support-send-body" onKeyDown={handleKeyDown}
           className="bg-white rounded-2xl shadow-xl max-w-md w-full p-6">
        <h2 id="support-send-title" className="text-lg font-bold text-slate-800">הפעולה הזו עלולה לשלוח משהו אמיתי</h2>
        <div id="support-send-body" className="text-sm text-slate-600 mt-2">
          <p>אתה במצב תמיכה. אם תמשיך, ייתכן שיישלח באמת:</p>
          <ul className="list-disc pr-5 mt-2 space-y-1">
            {categories.map(c => <li key={c}>{CATEGORY_TEXT[c] || c}</li>)}
          </ul>
          <p className="mt-3">אם תבטל — הפעולה לא תתבצע: שום דבר לא יישמר ולא יישלח.</p>
        </div>
        <div className="flex flex-wrap gap-2 mt-5 justify-end">
          <button type="button" onClick={() => answer(null)}
                  className="px-4 py-2 rounded-lg border border-slate-200 text-slate-700 text-sm font-semibold hover:bg-slate-50">
            ביטול
          </button>
          <button type="button" onClick={() => answer("session")}
                  className="px-4 py-2 rounded-lg border border-red-200 text-red-700 text-sm font-semibold hover:bg-red-50">
            כן, ואל תשאל שוב על זה עד היציאה
          </button>
          <button type="button" onClick={() => answer("once")}
                  className="px-4 py-2 rounded-lg bg-red-600 text-white text-sm font-semibold hover:bg-red-700">
            כן, הפעם
          </button>
        </div>
      </div>
    </div>
  );
}

let pending = null;  // one question at a time — several saves at once share the answer

// Resolves to "once" | "session" | null (cancelled).
export function askSupportSend(categories) {
  const key = [...categories].sort().join(",");
  if (pending && pending.key === key) return pending.promise;
  const previous = pending?.promise || Promise.resolve();
  const promise = previous.then(() => new Promise(resolve => {
    // Answered "until exit" while this one waited (e.g. several meeting saves at once).
    const confirmed = getConfirmedCategories();
    if (categories.every(c => confirmed.includes(c))) { resolve("session"); return; }
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    root.render(<Dialog categories={categories} onAnswer={value => {
      setTimeout(() => { root.unmount(); host.remove(); }, 0);
      resolve(value);
    }} />);
  }));
  const entry = { key, promise };
  pending = entry;
  promise.finally(() => { if (pending === entry) pending = null; });
  return promise;
}
