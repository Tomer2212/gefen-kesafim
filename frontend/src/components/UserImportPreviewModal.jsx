import { useFocusTrap } from "../hooks/useFocusTrap";

const ROLE_LABEL = { owner: "בעלים", manager: "מנהל/ת", advisor: "יועץ/ת" };

// The user Excel import's check BEFORE anything is sent (POST /schools/users/import/preview):
// every row with what will be sent and its problems. Rows with a problem are never sent; a
// clean row can be taken out ("הסר") — nothing is created until "הזמן".
export default function UserImportPreviewModal({ rows, onToggleRemove, onConfirm, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const toSend = rows.filter(r => !r.problems.length && !r.removed);
  const withProblems = rows.filter(r => r.problems.length).length;

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} onKeyDown={handleKeyDown} role="dialog" aria-modal="true" aria-labelledby="user-import-preview-title"
           className="bg-white rounded-2xl shadow-2xl w-full max-w-5xl p-6 flex flex-col gap-4 text-right max-h-[90vh]">
        <div>
          <h2 id="user-import-preview-title" className="text-lg font-bold text-slate-900">בדיקת הקובץ לפני שליחת ההזמנות</h2>
          <p className="text-sm text-slate-600 mt-1">
            {toSend.length} משתמשים יקבלו הזמנה במייל.
            {withProblems > 0 && ` ${withProblems} שורות עם בעיה לא יישלחו — אפשר לתקן אותן בקובץ ולייבא אותו שוב (משתמשים שכבר הוזמנו יסומנו אז כ"כבר קיים").`}
          </p>
        </div>
        <div className="overflow-auto border border-slate-100 rounded-xl">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 sticky top-0">
              <tr className="text-slate-500 text-xs">
                <th scope="col" className="px-3 py-2 font-semibold text-right">שורה</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right">שם מלא</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right">אימייל</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right">תפקיד</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right">טלפון עבודה</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right">מצב</th>
                <th scope="col" className="px-3 py-2 font-semibold text-right"><span className="sr-only">פעולה</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.rowNumber} className={`border-t border-slate-100 ${r.removed ? "opacity-50" : ""}`}>
                  <td className="px-3 py-2 text-slate-400">{r.rowNumber}</td>
                  <td className="px-3 py-2 text-slate-800">{r.full_name || "—"}</td>
                  <td className="px-3 py-2 text-slate-700" dir="ltr">{r.email || "—"}</td>
                  <td className="px-3 py-2 text-slate-700">{ROLE_LABEL[r.role] || r.role}</td>
                  <td className="px-3 py-2 text-slate-700" dir="ltr">{r.work_phone || "—"}</td>
                  <td className="px-3 py-2">
                    {r.problems.length
                      ? r.problems.map((p, i) => <p key={i} className="text-red-600 text-xs">{p.message}</p>)
                      : r.removed
                        ? <span className="text-slate-400 text-xs">הוסר — לא יוזמן</span>
                        : <span className="text-emerald-700 text-xs">✓ תקין</span>}
                  </td>
                  <td className="px-3 py-2">
                    {!r.problems.length && (
                      <button type="button" onClick={() => onToggleRemove(r.rowNumber)}
                              className="text-xs text-blue-600 hover:underline">
                        {r.removed ? "החזר" : "הסר"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex gap-2 justify-start">
          <button type="button" onClick={onConfirm} disabled={!toSend.length} className="btn-blue px-5 py-2 text-sm disabled:opacity-50">
            {toSend.length ? `הזמן ${toSend.length} משתמשים` : "אין משתמשים להזמנה"}
          </button>
          <button type="button" onClick={onCancel} className="btn-ghost px-5 py-2 text-sm">ביטול</button>
        </div>
      </div>
    </div>
  );
}
