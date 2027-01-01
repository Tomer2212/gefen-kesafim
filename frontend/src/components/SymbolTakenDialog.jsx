import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { useFocusTrap } from "../hooks/useFocusTrap";

const STATUS_NOTE = {
  directory: "הכרטיס הזה נמצא במאגר ואינו ברשימת הלקוחות.",
  pending_deletion: "הכרטיס הזה נמצא בסל המחזור.",
};

/** A card's symbol was changed to one another card of the org already has (server: `symbol_taken`).
 *  Nothing was saved — the edit stays open. The other card opens in a new tab so the edit isn't lost. */
export function SymbolTakenDialog({ detail, schoolName, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const navigate = useNavigate();
  const name = detail?.existing_school_name;
  const id = detail?.existing_school_id;
  // Two cards of one school can't be merged by the org itself — support merges them.
  const contactPrefill = {
    subject: `שני כרטיסים לאותו בית ספר — סמל מוסד ${detail?.symbol || ""}`,
    description: [
      `ניסיתי לשנות את סמל המוסד של הכרטיס "${schoolName || ""}" ל-${detail?.symbol || ""}, אבל הסמל הזה כבר שמור בכרטיס אחר${name ? `: "${name}"` : ""}.`,
      "",
      "אבקש לאחד את הכרטיסים / לבדוק איזה מהם הנכון.",
    ].join("\n"),
  };
  return createPortal(
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 px-4" dir="rtl"
         onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="symbol-taken-title"
           aria-describedby="symbol-taken-desc"
           onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
           className="bg-white rounded-2xl shadow-xl w-full max-w-md p-6">
        <h2 id="symbol-taken-title" className="text-lg font-bold text-slate-900 mb-3">
          סמל מוסד {detail?.symbol} כבר קיים
        </h2>
        <div id="symbol-taken-desc" className="text-sm text-slate-700 space-y-2">
          {name
            ? <p>הסמל הזה כבר שמור בכרטיס אחר: <strong>{name}</strong>.</p>
            : <p>הסמל הזה כבר שמור בכרטיס אחר בארגון שאין לך גישה אליו. פנו למנהל/ת.</p>}
          {STATUS_NOTE[detail?.existing_school_status] && <p>{STATUS_NOTE[detail.existing_school_status]}</p>}
          <p>כדי לא ליצור שני כרטיסים לאותו בית ספר, השינוי לא נשמר.</p>
          <p>אם שני הכרטיסים הם של אותו בית ספר — אל תמחקו אף אחד מהם. פנו אלינו ונאחד אותם, בלי לאבד פגישות, שיחות או פרטים.</p>
        </div>
        <div className="flex flex-wrap gap-2 justify-start mt-5">
          <button type="button" onClick={onClose}
                  className="px-4 py-2 rounded-lg bg-slate-100 text-slate-700 text-sm font-medium hover:bg-slate-200">
            חזרה לעריכה
          </button>
          {id && (
            <a href={`/school/${id}`} target="_blank" rel="noopener noreferrer"
               className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700">
              פתח את הכרטיס השני (בלשונית חדשה)
            </a>
          )}
          <button type="button" onClick={() => { onClose(); navigate("/contact", { state: { contactPrefill } }); }}
                  className="px-4 py-2 rounded-lg border border-blue-200 text-blue-700 text-sm font-medium hover:bg-blue-50">
            פנייה לתמיכה לאיחוד הכרטיסים
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
