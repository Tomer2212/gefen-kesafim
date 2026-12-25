import { useEffect, useState } from "react";
import { Database, PencilLine, FileSpreadsheet, Download } from "lucide-react";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { isDirectoryEnabled } from "./meetings/SchoolPickerCell";

// "+ הוסף בית ספר" (ניהול → בתי ספר and the home screen): one window for every way of adding schools
// (like the task type chooser) — from the directory, by hand (the full add page), or from an Excel
// file, plus the import template. An org without the directory doesn't see the directory option;
// without `onImport` (no can_import_schools) the Excel card and the template link are not shown.
export default function AddSchoolMethodChooser({ onClose, onFromDirectory, onManual, onImport, onDownloadTemplate }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [directoryOn, setDirectoryOn] = useState(null);

  useEffect(() => {
    let cancelled = false;
    isDirectoryEnabled().then(v => { if (!cancelled) setDirectoryOn(v); });
    return () => { cancelled = true; };
  }, []);

  const cols = 1 + (directoryOn ? 1 : 0) + (onImport ? 1 : 0);
  const cardCls = "text-right border border-slate-200 rounded-xl p-4 hover:border-blue-400 hover:bg-blue-50/50 transition-colors flex flex-col gap-2";

  return (
    <div className="fixed inset-0 z-[65] flex items-center justify-center bg-black/40 backdrop-blur-sm" dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="add-school-method-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl mx-4">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="add-school-method-title" className="font-bold text-black">הוספת בית ספר — איך להוסיף?</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>

        <div className={`p-6 grid gap-3 grid-cols-1 ${cols === 3 ? "sm:grid-cols-3" : cols === 2 ? "sm:grid-cols-2" : ""}`}>
          {directoryOn && (
            <button type="button" onClick={onFromDirectory} className={cardCls}>
              <Database aria-hidden="true" className="text-blue-500" size={28} strokeWidth={1.75} />
              <div className="font-semibold text-slate-800">הוספה מהמאגר</div>
              <div className="text-sm text-slate-500">מחפשים את בית הספר במאגר בתי הספר, ורוב הפרטים שלו כבר ממולאים.</div>
            </button>
          )}
          <button type="button" onClick={onManual} className={cardCls}>
            <PencilLine aria-hidden="true" className="text-blue-500" size={28} strokeWidth={1.75} />
            <div className="font-semibold text-slate-800">הוספה ידנית</div>
            <div className="text-sm text-slate-500">ממלאים בעצמכם את כל פרטי בית הספר בדף ההוספה.</div>
          </button>
          {onImport && (
            <button type="button" onClick={onImport} className={cardCls}>
              <FileSpreadsheet aria-hidden="true" className="text-blue-500" size={28} strokeWidth={1.75} />
              <div className="font-semibold text-slate-800">ייבוא מאקסל</div>
              <div className="text-sm text-slate-500">מוסיפים או מעדכנים הרבה בתי ספר בבת אחת מקובץ אקסל.</div>
            </button>
          )}
        </div>

        {onDownloadTemplate && (
          <div className="px-6 pb-5 -mt-1">
            <button type="button" onClick={onDownloadTemplate}
              className="inline-flex items-center gap-1.5 text-xs text-blue-600 hover:text-blue-800 hover:underline">
              <Download aria-hidden="true" size={14} />
              הורדת תבנית לייבוא בתי ספר (קובץ אקסל ריק עם הכותרות של כל השדות)
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
