import { useNavigate } from "react-router-dom";
import { useFocusTrap } from "../hooks/useFocusTrap";

// A report code the system doesn't know (not in any division's code list of the check's
// year) is left out of the Gefen–finance comparison on BOTH sides — see
// backend/logic/reconciler.py. The check records them as summary.unknown_report_codes
// ([{code, description, gefen_rows, finance_rows}]); the main run of a six-year split
// carries the union of its divisions' codes at the top level.

export function unknownCodesOf(result) {
  const codes = result?.unknown_report_codes ?? result?.summary?.unknown_report_codes;
  return Array.isArray(codes) ? codes : [];
}

function codeList(codes) {
  return codes.map(c => c.code).join(", ");
}

export function unknownCodesSentence(codes) {
  return codes.length === 1
    ? `בבדיקה נמצא קוד דיווח ${codes[0].code} אשר אינו מוכר למערכת. תוצאות השוואת גפן–כספים אינן כוללות אסמכתאות עם קוד דיווח זה.`
    : `בבדיקה נמצאו קודי דיווח ${codeList(codes)} אשר אינם מוכרים למערכת. תוצאות השוואת גפן–כספים אינן כוללות אסמכתאות עם קודי דיווח אלה.`;
}

function rowsText(c) {
  const parts = [];
  if (c.gefen_rows) parts.push(`${c.gefen_rows} בקובץ הגפן`);
  if (c.finance_rows) parts.push(`${c.finance_rows} בקובץ הכספים`);
  return parts.join(", ");
}

// Permanent record inside the check (סקירה / השוואה tabs) of what the popup told the user.
export function UnknownCodesNotice({ codes }) {
  if (!codes?.length) return null;
  return (
    <div role="note" className="anim-fade-up rounded-2xl p-4 text-sm text-right"
      style={{ background: "rgba(251,191,36,0.12)", border: "1px solid rgba(251,191,36,0.4)", color: "#92400e" }} dir="rtl">
      <p style={{ fontWeight: 700 }}>{unknownCodesSentence(codes)}</p>
      <ul className="mt-2 flex flex-col gap-1 text-xs">
        {codes.map(c => (
          <li key={c.code}>
            {`קוד ${c.code}${c.description ? ` — ${c.description}` : ""}`}
            {rowsText(c) && ` (${rowsText(c)} אסמכתאות שלא נכללו)`}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs">צוות התמיכה קיבל הודעה על הקוד ויבחן אותו. לאחר שהקוד יוסדר במערכת ניתן להריץ את הבדיקה מחדש.</p>
    </div>
  );
}

function fmtDateTime(d) {
  const pad = n => String(n).padStart(2, "0");
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} בשעה ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function unknownCodesContactPrefill({ codes, schoolName, academicYear, result, checkedAt }) {
  const summary = result?.summary ?? {};
  const gefenFiles = (summary.gefen_files ?? []).map(f => f.filename).filter(Boolean);
  const financeFile = summary.finance_file?.filename;
  const lines = [
    `במהלך בדיקה שביצעתי זוהה ${codes.length === 1 ? "קוד דיווח שאינו מוכר" : "קודי דיווח שאינם מוכרים"} למערכת, ואסמכתאות עם ${codes.length === 1 ? "קוד זה" : "קודים אלה"} לא נכללו בהשוואת גפן–כספים.`,
    "",
    `בית הספר: ${schoolName || "—"}`,
    academicYear ? `שנת לימודים: ${academicYear}` : null,
    `מועד הבדיקה: ${fmtDateTime(checkedAt ?? new Date())}`,
    ...codes.map(c => `קוד דיווח ${c.code}${c.description ? ` — ${c.description}` : ""}${rowsText(c) ? ` (${rowsText(c)})` : ""}`),
    gefenFiles.length ? `קבצי גפן: ${gefenFiles.join(", ")}` : null,
    financeFile ? `קובץ כספים: ${financeFile}` : null,
    "",
    "אבקש לקבל עדכון כאשר הקוד יתווסף למערכת, כדי שאוכל להריץ את הבדיקה מחדש.",
  ].filter(l => l !== null);
  return {
    subject: `בקשה לעדכון: קוד דיווח ${codeList(codes)} אינו מוכר במערכת`,
    description: lines.join("\n"),
  };
}

export function UnknownReportCodeModal({ codes, contactPrefill, onClose }) {
  const navigate = useNavigate();
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.45)" }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="unknown-code-title"
        onKeyDown={handleKeyDown} dir="rtl"
        className="bg-white rounded-2xl shadow-xl w-full max-w-md p-6 text-right">
        <h2 id="unknown-code-title" className="text-base mb-3" style={{ fontWeight: 800, color: "#0f172a" }}>
          {codes.length === 1 ? "נמצא קוד דיווח לא מוכר" : "נמצאו קודי דיווח לא מוכרים"}
        </h2>
        <p className="text-sm text-slate-700 leading-relaxed">{unknownCodesSentence(codes)}</p>
        <p className="text-sm text-slate-700 leading-relaxed mt-2">
          נפתחה פנייה לצוות התמיכה כדי לבחון את מהות הקוד החדש. כדי לקבל עדכון כשהקוד יוסדר במערכת, ניתן לפתוח פנייה עם פירוט המקרה.
        </p>
        <div className="flex gap-3 items-center mt-5">
          <button type="button" onClick={onClose} className="btn-blue flex-1 py-2.5 text-sm">אישור</button>
          <button type="button"
            onClick={() => { onClose(); navigate("/contact", { state: { contactPrefill } }); }}
            className="flex-1 py-2.5 text-sm rounded-xl"
            style={{ fontWeight: 600, border: "1.5px solid #e2e8f0", color: "#0070F3" }}>
            צור קשר
          </button>
        </div>
      </div>
    </div>
  );
}
