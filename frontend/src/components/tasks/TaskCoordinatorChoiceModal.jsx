import { useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

const COORDINATOR_TYPE_LABELS = { gefen: "גפן", current: "שוטף" };
const DIVISION_LABELS = { tichon: "תיכון", chativa: 'חט"ב', both: 'תיכון וחט"ב' };

// Shown after a send returns 409 with coordinator_conflicts: a combined "גפן+שוטף" meeting gets
// one link, but the school card names different גפן and שוטף coordinators (usually changed after
// the task was created) — the manager picks who gets it. Same choice as the wizard's
// TaskMeetingResolutionModal, saved through PATCH /tasks/{id}/meeting-overrides/{sid}; once every
// school has a choice, onRetry re-sends to them.
export default function TaskCoordinatorChoiceModal({ taskId, conflicts, onClose, onRetry }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [chosen, setChosen] = useState({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const allChosen = conflicts.every(c => chosen[c.school_id]);

  async function handleSaveAndRetry() {
    setSaving(true);
    setError(null);
    try {
      for (const c of conflicts) {
        await axios.patch(`/tasks/${taskId}/meeting-overrides/${c.school_id}`, {
          meeting_service_type: "gefen_current", coordinator_type: chosen[c.school_id],
        });
      }
      await onRetry(conflicts.map(c => c.school_id));
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : detail?.message || "שמירת הבחירה נכשלה — נסו שוב.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/40 backdrop-blur-sm" dir="rtl">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="coordinator-choice-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg mx-4 max-h-[85vh] flex flex-col"
      >
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="coordinator-choice-title" className="font-bold text-black">
            למי לשלוח את בקשת התיאום?
          </h2>
          <button onClick={onClose} aria-label="סגור" className="p-1.5 rounded-lg hover:bg-slate-100 text-slate-400">
            <svg aria-hidden="true" className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-3">
          <p className="text-xs text-slate-500">
            לפגישת גפן+שוטף נשלחת בקשת תיאום אחת, אבל לגפן ולשוטף מוגדרים בבית הספר אחראי/ות תיאום שונים.
            בחרו למי לשלוח. הבחירה נשמרת למשימה הזו בלבד, ופרטי בית הספר לא משתנים.
          </p>
          <p className="text-xs text-slate-500">
            אם בית הספר קובע את פגישת הגפן ואת פגישת השוטף בנפרד, סמנו "פגישות גפן ושוטף נקבעות בנפרד" בתוכנית העבודה שלו
            (כרטיס בית הספר ← עריכה ← תוכנית עבודה). אז יישלחו שתי בקשות נפרדות, כל אחת לאחראי/ת התיאום שלה, ולא תידרש בחירה.
          </p>
          {conflicts.map(c => (
            <fieldset key={c.school_id} className="border border-slate-200 rounded-xl p-3 space-y-2">
              <legend className="text-sm font-semibold text-slate-800 px-1">{c.school_name}</legend>
              {(c.scopes || []).map((sc, i) => (
                <p key={i} className="text-xs text-slate-600">
                  {sc.stage_scope && DIVISION_LABELS[sc.stage_scope] && <b>{DIVISION_LABELS[sc.stage_scope]}: </b>}
                  גפן — {sc.gefen?.name} (<bdi>{sc.gefen?.email}</bdi>) · שוטף — {sc.current?.name} (<bdi>{sc.current?.email}</bdi>)
                </p>
              ))}
              <div className="flex items-center gap-1.5 flex-wrap">
                {["gefen", "current"].map(type => {
                  const selected = chosen[c.school_id] === type;
                  return (
                    <button
                      key={type}
                      type="button"
                      aria-pressed={selected}
                      disabled={saving}
                      onClick={() => setChosen(prev => ({ ...prev, [c.school_id]: type }))}
                      className={`text-xs px-2.5 py-1.5 rounded-lg font-medium border disabled:opacity-50 ${
                        selected ? "bg-blue-600 text-white border-blue-600" : "bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
                      }`}
                    >
                      לאחראי/ת התיאום של {COORDINATOR_TYPE_LABELS[type]} ({c.scopes?.[0]?.[type]?.name})
                    </button>
                  );
                })}
              </div>
            </fieldset>
          ))}
          {error && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}
        </div>

        <div className="flex justify-end gap-2 px-6 py-4 border-t border-slate-100">
          <button onClick={onClose} className="px-4 py-2 rounded-xl text-sm font-medium text-slate-600 hover:bg-slate-100">
            ביטול
          </button>
          <button
            onClick={handleSaveAndRetry}
            disabled={saving || !allChosen}
            className="px-4 py-2 rounded-xl text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60"
          >
            {saving ? "שומר..." : "שמור ושלח"}
          </button>
        </div>
      </div>
    </div>
  );
}
