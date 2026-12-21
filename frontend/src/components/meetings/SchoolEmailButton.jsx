import { useState } from "react";
import axios from "axios";
import { Mail } from "lucide-react";
import { useNoteEmail } from "../../context/NoteEmailContext";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { chipText } from "./RecipientChipsInput";
import { formatTime } from "./noteDialogs";

// ✉ in the header of a card's "אנשי קשר" (school card, district / ownership card): opens an empty
// email to the card's contacts (NoteEmailComposer, context "school"). With saved drafts of the
// caller in this card, it first lists them ("טיוטות שמורות") next to "+ מייל חדש".
// Rendered only when the org has its Microsoft connection (the caller checks).
export default function SchoolEmailButton({ schoolId, schoolName, surface, className = "" }) {
  const { openNoteEmail, emailWindows } = useNoteEmail();
  const openDraftIds = new Set((emailWindows || []).map(w => w.draftId).filter(Boolean));
  const [drafts, setDrafts] = useState(null); // null = list closed
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  function open(draftId = null) {
    setDrafts(null);
    openNoteEmail({ context: "school", schoolId, schoolName, surface, draftId });
  }

  async function onClick() {
    if (loading) return;
    setLoading(true);
    setError("");
    try {
      const { data } = await axios.get(`/schools/${schoolId}/school-email/options`);
      if (data.drafts?.length) setDrafts(data.drafts);
      else open();
    } catch {
      open(); // the window itself explains what failed
    } finally {
      setLoading(false);
    }
  }

  async function remove(d) {
    try {
      await axios.delete(`/schools/${schoolId}/school-email/drafts/${d.id}`);
      const left = drafts.filter(x => x.id !== d.id);
      setDrafts(left.length ? left : null);
    } catch {
      setError("מחיקת הטיוטה נכשלה — נסו שוב");
    }
  }

  return (
    <>
      <button type="button" onClick={onClick} disabled={loading}
        aria-label="שליחת מייל לאנשי הקשר" title="שליחת מייל לאנשי הקשר (מתיבת הדואר שלך)"
        className={`w-7 h-7 rounded-lg text-slate-500 hover:bg-white hover:text-indigo-600 flex items-center justify-center shrink-0 disabled:opacity-50 ${className}`}>
        <Mail className="w-4 h-4" aria-hidden="true" />
      </button>
      {drafts && (
        <DraftsDialog drafts={drafts} error={error} openDraftIds={openDraftIds} onNew={() => open()} onOpen={d => open(d.id)}
          onDelete={remove} onClose={() => setDrafts(null)} />
      )}
    </>
  );
}

function DraftsDialog({ drafts, error, openDraftIds, onNew, onOpen, onDelete, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [confirm, setConfirm] = useState(null);
  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="school-email-drafts-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-5 w-[520px] max-w-[calc(100vw-32px)] max-h-[80vh] flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h2 id="school-email-drafts-title" className="text-base font-bold text-slate-800 flex-1">טיוטות שמורות</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-700">✕</button>
        </div>
        <button type="button" onClick={onNew} className="btn-blue text-sm px-4 py-2 self-start">+ מייל חדש</button>
        {error && <div role="alert" className="text-xs text-red-600">{error}</div>}
        <ul className="flex-1 min-h-0 overflow-y-auto flex flex-col gap-2">
          {drafts.map(d => {
            const when = new Date(d.updated_at);
            const people = (d.to || []).map(chipText).join(", ");
            return (
              <li key={d.id} className="border border-slate-200 rounded-xl px-3 py-2 bg-white flex items-center gap-3">
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-semibold text-slate-800 truncate">{d.subject || "(ללא נושא)"}</div>
                  <div className="text-xs text-slate-500 truncate">
                    {people ? `אל: ${people}` : "ללא נמענים"}
                    {d.attachments_count ? ` · 📎 ${d.attachments_count}` : ""}
                    {" · "}{when.toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit" })} {formatTime(when)}
                  </div>
                </div>
                {confirm === d.id ? (
                  <>
                    <span className="text-xs text-slate-600">למחוק?</span>
                    <button type="button" onClick={() => { setConfirm(null); onDelete(d); }}
                      className="text-xs px-3 py-1 rounded-full bg-red-600 text-white hover:bg-red-700">כן</button>
                    <button type="button" onClick={() => setConfirm(null)}
                      className="text-xs px-3 py-1 rounded-full border border-slate-300 text-slate-600">לא</button>
                  </>
                ) : (
                  <>
                    <button type="button" onClick={() => onOpen(d)} className="text-xs px-3 py-1 rounded-full border border-blue-300 text-blue-700 hover:bg-blue-50 font-semibold">
                      {openDraftIds.has(d.id) ? "פתוחה — עבור אליה" : "פתח"}
                    </button>
                    {/* A draft open in a window is deleted from that window (🗑), never from here —
                        the window would otherwise keep editing a draft that no longer exists. */}
                    {!openDraftIds.has(d.id) && (
                      <button type="button" onClick={() => setConfirm(d.id)} aria-label={`מחק את הטיוטה ${d.subject || ""}`}
                        className="text-slate-400 hover:text-red-600 text-sm px-1">✕</button>
                    )}
                  </>
                )}
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
