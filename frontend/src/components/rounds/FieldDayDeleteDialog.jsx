import { useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// Deleting an advisor's field day — every place that deletes one opens this window first.
// It asks the server what sent links still offer the day (GET /rounds/field-days/{id}/impact,
// or the links a 409 field_day_in_links already returned); with none, a short "למחוק?"; with
// some, the schools and what happens to each request, and the delete goes with confirm_links
// (backend field_day_links: the day leaves those links; a request left without a day is removed
// and its school shows "חסרה פגישה ולא נשלחה בקשה").
// deleteUrl = the DELETE endpoint for this day (setup or round), title = "ב' 14/12 · יוסי".

export default function FieldDayDeleteDialog({ fieldDayId, deleteUrl, title, links: givenLinks, onDone, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [links, setLinks] = useState(givenLinks ?? null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (givenLinks) return;
    axios.get(`/rounds/field-days/${fieldDayId}/impact`)
      .then(r => setLinks(r.data.links || []))
      .catch(() => setError("לא הצלחנו לבדוק אם היום כבר נשלח לבתי ספר. נסו שוב."));
  }, [fieldDayId, givenLinks]);

  async function remove() {
    setBusy(true);
    setError("");
    try {
      const r = await axios.delete(deleteUrl, { params: links?.length ? { confirm_links: true } : {} });
      onDone?.(r.data);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail?.code === "field_day_in_links") setLinks(detail.links || []); // sent meanwhile: show them
      else setError("המחיקה נכשלה. נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  const schools = links ? [...new Set(links.map(l => l.school_id))].length : 0;
  return (
    <div className="fixed inset-0 z-[95] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="fd-del-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-lg w-full p-5 flex flex-col gap-3 max-h-[90vh] overflow-y-auto">
        <h2 id="fd-del-title" className="text-lg font-bold text-slate-900">מחיקת יום השטח {title}</h2>
        {links === null && !error && <p role="status" aria-label="בודק" className="text-slate-600">בודק אם היום כבר נשלח לבתי ספר...</p>}
        {links && links.length === 0 && <p className="text-slate-800">היום לא נשלח לאף בית ספר. למחוק אותו?</p>}
        {links && links.length > 0 && (
          <>
            <p className="text-slate-800">
              <b>{schools === 1 ? "לבית ספר אחד" : `ל־${schools} בתי ספר`} כבר נשלח קישור שמציע את היום הזה.</b> אם תמחקו, היום יוסר גם מהקישורים שלהם:
            </p>
            <ul className="flex flex-col divide-y divide-slate-100 border border-slate-200 rounded-lg text-sm">
              {links.map(l => (
                <li key={`${l.token_id}-${l.key}`} className="px-3 py-2">
                  <b>{l.school_name}</b> · {l.task_name}{l.label && ` · ${l.label}`}
                  <span className={`block ${l.last_day ? "text-red-700" : "text-slate-600"}`}>
                    {l.last_day
                      ? "זה היום היחיד שהוצע בבקשה הזו — היא תבוטל, ובסבב בית הספר יופיע כ'חסרה פגישה ולא נשלחה בקשה'."
                      : "היום יוסר מהקישור; שאר הימים נשארים."}
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onCancel} className="px-4 py-1.5 rounded-lg border border-slate-400 bg-white">ביטול</button>
          <button type="button" onClick={remove} disabled={busy || links === null}
            className="px-4 py-1.5 rounded-lg bg-red-600 text-white disabled:opacity-40">
            {busy ? "מוחק..." : links?.length ? "כן, למחוק ולעדכן את הקישורים" : "כן, למחוק"}
          </button>
        </div>
      </div>
    </div>
  );
}
