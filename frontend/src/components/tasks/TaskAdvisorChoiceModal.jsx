import { useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import AdvisorChoiceList, { choiceKey, openChoiceItems } from "./AdvisorChoiceList";

// An existing task's "which of the card's advisors" questions — opened from a school the send held
// back (skip_reason advisor_choice_open: e.g. a second advisor was added to its card after the
// task was created). GET /tasks/{id}/advisor-choice-questions; each answer is saved at once through
// PATCH /tasks/{id}/meeting-overrides/{sid}. onDone(): the caller reloads and offers to send again.
export default function TaskAdvisorChoiceModal({ taskId, onlySchoolIds = null, onDone, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [picks, setPicks] = useState({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(null);

  useEffect(() => {
    axios.get(`/tasks/${taskId}/advisor-choice-questions`)
      .then(r => {
        const only = onlySchoolIds ? new Set(onlySchoolIds) : null;
        setItems((r.data?.schools || [])
          .filter(s => !only || only.has(s.school_id))
          .flatMap(s => s.advisor_choice.map(q => ({ schoolId: s.school_id, schoolName: s.school_name, q }))));
      })
      .catch(() => setFailed(true));
  }, [taskId]); // eslint-disable-line react-hooks/exhaustive-deps

  async function choose(list, ids) {
    setSaving(true);
    setSaveError(null);
    const next = { ...picks };
    try {
      for (const it of list) {
        const chosen = ids || it.q.advisor_ids;
        await axios.patch(`/tasks/${taskId}/meeting-overrides/${it.schoolId}`, { advisor_choice_key: it.q.key, advisor_ids: chosen });
        next[choiceKey(it.schoolId, it.q.key)] = chosen;
      }
    } catch {
      setSaveError("שמירת הבחירה נכשלה — נסו שוב.");
    } finally {
      setPicks(next);
      setSaving(false);
    }
  }

  const open = items ? openChoiceItems(items, picks) : [];

  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="task-advisor-choice-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl max-h-[85vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="task-advisor-choice-title" className="font-bold text-slate-800">עם מי לקבוע את הפגישה?</h2>
          <p className="text-xs text-slate-500 mt-1">
            בבתי הספר האלה מוגדר יותר מיועץ מלווה אחד מאותו סוג, ולכן ההודעה שלהם לא נשלחה. אחרי הבחירה אפשר לשלוח להם שוב.
          </p>
        </div>
        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-3 text-sm">
          {failed ? (
            <p role="alert" className="text-red-600">טעינת השאלות נכשלה — נסו שוב.</p>
          ) : !items ? (
            <p role="status" aria-label="טוען" className="text-slate-500">טוען...</p>
          ) : !items.length ? (
            <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">אין בתי ספר שצריך לבחור להם יועץ ✓</p>
          ) : (
            <AdvisorChoiceList items={items} picks={picks} onChoose={choose} disabled={saving} />
          )}
          {saveError && <p role="alert" className="text-red-600 bg-red-50 rounded-lg px-3 py-2">{saveError}</p>}
        </div>
        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">
            סגור
          </button>
          <button type="button" onClick={onDone} disabled={saving || !items || open.length > 0}
            className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60">
            סיום
          </button>
        </div>
      </div>
    </div>
  );
}
