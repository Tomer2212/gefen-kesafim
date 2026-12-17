import { useState } from "react";
import { downloadTableExcel, downloadTablePdf } from "./meetingsExport";

function DownloadIcon() {
  return (
    <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
      <polyline points="7 10 12 15 17 10"/>
      <line x1="12" y1="15" x2="12" y2="3"/>
    </svg>
  );
}

// PDF + Excel download of the given meetings (the rows the table shows, or the marked ones).
// buildTable(meetings) → {headers, rows, boldColumns} (meetingsExport.js).
// selection (optional) = the "סמן פגישות" toggle left of the buttons: {active, count, onStart, onStop}.
// While marked rows exist, "נבחרו X פגישות" shows right of everything, with the page's own actions
// on them: leadingActions right of the downloads, trailingActions left of "ביטול סימון".
export default function MeetingsExportButtons({ meetings, buildTable, title, fileName, className = "", selection, leadingActions, trailingActions }) {
  const [busy, setBusy] = useState(null); // "pdf" | "excel" | null
  const [error, setError] = useState("");
  const empty = !meetings || meetings.length === 0;

  async function download(kind) {
    setError("");
    setBusy(kind);
    try {
      const table = await buildTable(meetings);
      if (kind === "pdf") await downloadTablePdf(table, { title, fileName });
      else await downloadTableExcel(table, { fileName });
    } catch {
      setError(kind === "pdf" ? "הורדת ה-PDF נכשלה, נסה שוב" : "הורדת קובץ ה-Excel נכשלה, נסה שוב");
    } finally {
      setBusy(null);
    }
  }

  const btnCls = "text-xs px-3 py-1.5 rounded-xl font-semibold transition-colors flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed";
  return (
    <div className={`flex flex-wrap items-center gap-2 ${className}`}>
      {error && <span role="alert" className="text-xs text-red-600">{error}</span>}
      {selection?.active && selection.count > 0 && (
        <span className="text-sm text-slate-600 font-medium" role="status">נבחרו {selection.count} פגישות</span>
      )}
      {selection?.active && selection.count > 0 && leadingActions}
      <button type="button" onClick={() => download("pdf")} disabled={empty || !!busy}
        className={`${btnCls} bg-red-50 text-red-700 border border-red-200 hover:bg-red-100`} aria-label="הורד PDF">
        <DownloadIcon />
        {busy === "pdf" ? "מכין..." : "PDF"}
      </button>
      <button type="button" onClick={() => download("excel")} disabled={empty || !!busy}
        className={`${btnCls} bg-green-50 text-green-700 border border-green-200 hover:bg-green-100`} aria-label="הורד Excel">
        <DownloadIcon />
        {busy === "excel" ? "מכין..." : "Excel"}
      </button>
      {selection && (selection.active ? (
        <>
          <button type="button" onClick={selection.onStop}
            className="text-xs px-3 py-1.5 rounded-xl border border-slate-200 text-slate-600 hover:bg-slate-50 transition-colors">
            ביטול סימון
          </button>
          {selection.count > 0 && trailingActions}
        </>
      ) : (
        <button type="button" onClick={selection.onStart}
          className="text-xs px-3 py-1.5 rounded-xl border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 transition-colors font-semibold">
          סמן פגישות
        </button>
      ))}
    </div>
  );
}
