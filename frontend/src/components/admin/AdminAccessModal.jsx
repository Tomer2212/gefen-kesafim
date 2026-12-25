import { useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// "הרשאות ניהול" — which ניהול tabs (and actions inside them) one advisor may open.
// The advisor stays an advisor everywhere else. Nothing is ticked in advance: only what is
// ticked here and saved opens. The server enforces every choice (backend/admin_access.py).
export default function AdminAccessModal({ user, options, granted, onSaved, onClose }) {
  const initial = new Set(granted || []);
  const [selected, setSelected] = useState(() => new Set(initial));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [askSave, setAskSave] = useState(false);

  const dirty = selected.size !== initial.size || [...selected].some(k => !initial.has(k));
  const { ref, handleKeyDown } = useFocusTrap(() => requestClose());

  function requestClose() {
    if (saving) return;
    if (dirty) setAskSave(true);
    else onClose();
  }

  function toggle(key, parent) {
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
        // Removing a tab removes the actions inside it.
        if (!parent) (options.actions || []).filter(a => a.parent === key).forEach(a => next.delete(a.key));
      } else {
        next.add(key);
      }
      return next;
    });
  }

  async function save() {
    setSaving(true);
    setError("");
    try {
      const res = await axios.put(`/schools/permissions/admin-access/${user.id}`, { keys: [...selected] });
      onSaved(res.data?.keys || [...selected]);
      onClose();
    } catch (e) {
      const d = e?.response?.data?.detail;
      setError(typeof d === "string" ? d : "השמירה נכשלה — נסה שוב");
      setAskSave(false);
    } finally {
      setSaving(false);
    }
  }

  const name = user.full_name || user.email;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm" dir="rtl"
      onMouseDown={e => { if (e.target === e.currentTarget) requestClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="admin-access-title"
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg mx-4 max-h-[90vh] flex flex-col">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="admin-access-title" className="font-bold text-black">הרשאות ניהול — {name}</h2>
          <button type="button" onClick={requestClose} aria-label="סגור"
            className="p-1.5 rounded-lg hover:bg-slate-100 transition-colors text-slate-400">
            <svg aria-hidden="true" className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4">
          <p className="text-sm text-slate-600 mb-4">
            {name} יישאר/תישאר יועץ/ת בכל המערכת. סמנו לאילו טאבים בלשונית "ניהול" תהיה גישה.
            בתוך הטאב רואים את המידע של כל הארגון.
          </p>
          <div className="space-y-2">
            {(options.tabs || []).map(tab => {
              const on = selected.has(tab.key);
              const actions = (options.actions || []).filter(a => a.parent === tab.key);
              return (
                <div key={tab.key} className={`rounded-xl border px-3 py-2.5 transition-colors ${on ? "border-blue-300 bg-blue-50" : "border-slate-200"}`}>
                  <label htmlFor={`aa-${tab.key}`} className="flex items-center gap-2.5 cursor-pointer">
                    <input id={`aa-${tab.key}`} type="checkbox" checked={on} disabled={saving}
                      onChange={() => toggle(tab.key, null)} className="w-4 h-4 accent-blue-600" />
                    <span className="text-sm font-semibold text-black">{tab.label}</span>
                  </label>
                  {on && actions.length > 0 && (
                    <div className="mt-2 mr-7 space-y-1.5">
                      {actions.map(a => (
                        <label key={a.key} htmlFor={`aa-${a.key}`} className="flex items-center gap-2 cursor-pointer">
                          <input id={`aa-${a.key}`} type="checkbox" checked={selected.has(a.key)} disabled={saving}
                            onChange={() => toggle(a.key, tab.key)} className="w-4 h-4 accent-blue-600" />
                          <span className="text-xs text-slate-700">{a.label}</span>
                        </label>
                      ))}
                      {!actions.some(a => selected.has(a.key)) && (
                        <p className="text-[11px] text-slate-400">בלי סימון כאן — צפייה בלבד.</p>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          {error && <p role="alert" className="mt-3 text-sm text-red-600">{error}</p>}
        </div>

        <div className="px-6 py-4 border-t border-slate-100 flex items-center justify-end gap-3">
          <button type="button" onClick={save} disabled={!dirty || saving}
            className="btn-primary px-5 py-2 text-sm disabled:opacity-50">
            {saving ? "שומר..." : "שמור"}
          </button>
          <button type="button" onClick={requestClose} disabled={saving} className="btn-ghost px-5 py-2 text-sm">ביטול</button>
        </div>

        {askSave && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-black/30 rounded-2xl"
            role="alertdialog" aria-modal="true" aria-labelledby="admin-access-ask">
            <div className="bg-white rounded-xl shadow-xl p-5 mx-4 max-w-sm w-full">
              <p id="admin-access-ask" className="font-semibold text-black mb-4">לשמור את השינויים?</p>
              <div className="flex gap-2 justify-end flex-wrap">
                <button type="button" onClick={save} disabled={saving} className="btn-primary px-4 py-2 text-sm">כן, שמור</button>
                <button type="button" onClick={onClose} disabled={saving} className="btn-ghost px-4 py-2 text-sm">לא, צא בלי לשמור</button>
                <button type="button" autoFocus onClick={() => setAskSave(false)} disabled={saving} className="btn-ghost px-4 py-2 text-sm">חזרה</button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
