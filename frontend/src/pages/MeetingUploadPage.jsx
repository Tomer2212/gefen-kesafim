import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import logoImg from "../assets/logo.png";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { SwapFileButton } from "../components/YearMismatchModal";
import HowToDownload, { hasDownloadGuide } from "../components/upload/FileDownloadGuide";

const UPLOAD_TIMEOUT_MS = 180000;
const MAX_CHECKLIST_POLLS = 40;

function formatDateDDMMYYYY(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

// Shown after an actual send (partial or full) — always lists what WAS received,
// independently of whether anything was also rejected, so a mixed batch never reads
// as a total failure (this is the direct fix for the "no feedback" bug: a secretary
// whose files really did arrive must never be left thinking nothing went through).
function UploadResultModal({ mode, title, message, received, rejected, missing, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const isError = mode === "error";
  const hasReceived = (received || []).length > 0;
  const hasRejected = (rejected || []).length > 0;
  const allReceived = mode === "complete";
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="upload-result-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-sm flex flex-col gap-3 text-center">
        <span className="text-3xl" aria-hidden="true">{isError ? "❌" : allReceived ? "🎉" : hasReceived ? "✓" : "⚠️"}</span>
        <h2 id="upload-result-title" className="text-base font-bold text-slate-800">
          {isError ? title : allReceived ? "תודה רבה! כל הקבצים הנדרשים התקבלו" : hasReceived ? "הקבצים נשלחו" : "לא נשלחו קבצים"}
        </h2>
        {isError && (
          <p role="alert" className="text-sm text-slate-600 leading-relaxed">{message}</p>
        )}
        {hasReceived && (
          <div role="status" className="text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-2 text-right">
            <p className="font-semibold mb-1">✓ התקבלו בהצלחה:</p>
            <ul className="space-y-0.5">
              {received.map((f, i) => <li key={i}>{f}</li>)}
            </ul>
          </div>
        )}
        {hasRejected && (
          <div role="alert" className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2 text-right">
            <p className="font-semibold mb-1">✗ לא התקבלו:</p>
            <ul className="space-y-0.5">
              {rejected.map((r, i) => <li key={i}><b>{r.filename}</b>: {r.reason}</li>)}
            </ul>
          </div>
        )}
        {!isError && !allReceived && missing?.length > 0 && (
          <p className="text-sm text-slate-600 leading-relaxed">
            עדיין חסר: <b>{missing.join(", ")}</b>
          </p>
        )}
        <button type="button" onClick={onClose}
          className="mt-2 px-6 py-2.5 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors self-center">
          הבנתי
        </button>
      </div>
    </div>
  );
}

const FILE_KIND_LABEL = {
  tikhnun: "קובץ תכנון",
  gefen: "קובץ דיווח ביצוע",
  kesafim2000: "קובץ כספים2000",
  payscool: "קובץ פייסקול",
  schoolcash: "קובץ סקולקאש",
};

// Turns a failed request into something the secretary can act on — these all used to read as
// one generic "error in sending", which looks like a system fault even when it's fixable on
// her side. Per-file problems never land here: they come back in the review screen.
function requestErrorMessage(err) {
  if (err?.code === "ECONNABORTED") {
    return "הבדיקה ארכה זמן רב מדי — ייתכן שהחיבור איטי או שהקבצים גדולים. נסו שוב, ומומלץ להעלות רק את הקבצים הנדרשים.";
  }
  if (!err?.response) {
    return "לא הצלחנו לקרוא את הקבצים או להתחבר לשרת. סגרו קבצים שפתוחים באקסל, בחרו אותם מחדש ונסו שוב.";
  }
  const status = err.response.status;
  if (status === 410 || status === 404) {
    return "הקישור אינו בתוקף. אנא פנו ליועץ שלכם לקבלת קישור חדש.";
  }
  if (status === 413) {
    return "הקבצים גדולים מדי להעלאה בבת אחת. נסו להעלות אותם בקבוצות קטנות יותר.";
  }
  const detail = err.response.data?.detail;
  if (status === 400 && typeof detail === "string") return detail;
  return "אירעה תקלה זמנית בשרת שלנו, והיא אינה קשורה לקבצים שלכם. נסו שוב בעוד דקה, ואם זה חוזר פנו ליועץ.";
}

// Review-before-commit screen: shows the per-file validation result BEFORE anything is
// actually saved, so the user can fix problems or knowingly send only what's valid —
// instead of the old "upload immediately, find out after the fact" flow. Same row layout and
// swap/remove actions as YearMismatchModal, the advisor-side equivalent of this screen.
function FileReviewModal({ rows, academicYear, sending, onSend, onSwap, onRemove, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const validCount = rows.filter(r => r.valid).length;
  const invalidCount = rows.length - validCount;
  const checking = rows.some(r => r.checking);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="file-review-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-xl flex flex-col gap-3 max-h-[90vh]">
        <h2 id="file-review-title" className="text-base font-bold text-slate-800 text-center">
          {invalidCount === 0 ? "בדיקת הקבצים" : "יש בעיה בחלק מהקבצים"}
        </h2>
        <p className="text-sm text-slate-600 text-center leading-relaxed">
          {invalidCount === 0
            ? "כל הקבצים תקינים ואפשר לשלוח אותם."
            : <>נדרשים קבצים של שנת הלימודים <b>{academicYear}</b>. החליפו או הסירו את הקבצים המסומנים באדום.</>}
        </p>
        <ul className="flex flex-col gap-2 overflow-y-auto min-h-0">
          {rows.map((row, i) => {
            const yearMismatch = !row.valid && row.detectedYear && row.detectedYear !== academicYear;
            return (
              <li key={row.id} className={`flex items-start gap-2 flex-wrap border rounded-xl px-3 py-2.5 ${row.valid ? "border-slate-200" : "border-red-200 bg-red-50"}`}>
                <div className="flex-1 min-w-[12rem]">
                  <div className="text-sm font-semibold text-slate-800">
                    <span aria-hidden="true" className={row.valid ? "text-green-600" : "text-red-600"}>{row.valid ? "✓ " : "✗ "}</span>
                    {FILE_KIND_LABEL[row.kind] || "קובץ"}
                  </div>
                  <div className="text-xs text-slate-500 break-words">{row.filename}</div>
                  {row.checking && <div role="status" className="text-xs text-blue-600 mt-1">בודק את הקובץ...</div>}
                  {!row.checking && row.valid && row.detectedYear && (
                    <div className="text-xs font-semibold text-green-600 mt-1">זוהתה שנת לימודים: {row.detectedYear}</div>
                  )}
                  {!row.checking && yearMismatch && (
                    <div role="alert" className="text-xs font-semibold text-red-600 mt-1">
                      זוהתה שנת לימודים: {row.detectedYear} — נדרשת {academicYear}
                    </div>
                  )}
                  {!row.checking && !row.valid && !yearMismatch && (
                    <div role="alert" className="text-xs font-semibold text-red-600 mt-1">{row.reason}</div>
                  )}
                  {!row.checking && !row.valid && row.status === "unscoped_budget" && (
                    <div className="mt-1"><HowToDownload guideKey={row.kind} /></div>
                  )}
                  {!row.checking && row.swapError && (
                    <div role="alert" className="text-xs text-amber-700 mt-1">הקובץ החלופי לא נבדק: {row.swapError}</div>
                  )}
                </div>
                {!row.valid && (
                  <SwapFileButton
                    rowId={`upload-swap-${academicYear}-${row.id}`}
                    disabled={row.checking || sending}
                    onPick={file => onSwap(i, file)}
                  />
                )}
                <button type="button" onClick={() => onRemove(i)} disabled={row.checking || sending}
                  aria-label={`הסרת ${row.filename}`}
                  className="shrink-0 px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-semibold text-slate-600 hover:bg-slate-50 transition-colors disabled:opacity-50">
                  הסר
                </button>
              </li>
            );
          })}
        </ul>
        <div className="flex flex-col gap-2 mt-1">
          <button type="button" onClick={onSend} disabled={sending || checking || validCount === 0}
            className="w-full py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors disabled:opacity-50">
            {sending ? "שולח..." : invalidCount === 0 ? "שליחה" : `שליחה חלקית (${validCount} קבצים תקינים)`}
          </button>
          <button type="button" onClick={onCancel} disabled={sending}
            className="w-full py-2 text-slate-500 hover:text-slate-700 text-sm transition-colors disabled:opacity-50">
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

// The checklist grouped for the eye: two areas side by side ("ממערכת גפן" / from the school's
// finance software), in each one title per kind of file — its hint and "איך מורידים?" once —
// and under it a row per budget / division. Only the layout; every item is still one row.
// Short on purpose: the list's heading already says they are all Excel files.
const GROUP_TITLES = { tikhnun: "תכנון תקציב", gefen: "דיווח ביצוע", finance: "פירוט הוצאות" };
const SOFTWARE_NAMES = { kesafim2000: "כספים2000", payscool: "פייסקול", schoolcash: "סקולקאש" };

function rowName(item) {
  return [item.budget_name, item.division_label].filter(Boolean).join(" · ");
}

function groupItems(items) {
  const groups = [];
  const byKey = {};
  items.forEach(item => {
    // An item of an unknown kind (an old saved request) stays a row of its own, under its full name.
    const key = GROUP_TITLES[item.kind] ? `${item.kind}|${item.finance_software || ""}` : `single|${item.item_key || item.label}`;
    if (!byKey[key]) {
      byKey[key] = { key, kind: item.kind, financeSoftware: item.finance_software, items: [] };
      groups.push(byKey[key]);
    }
    byKey[key].items.push(item);
  });
  return groups;
}

function StatusMark({ done }) {
  return (
    <span aria-hidden="true" className={`shrink-0 w-4 text-center ${done ? "text-green-600" : "text-slate-400"}`}>
      {done ? "✓" : "○"}
    </span>
  );
}

// One file to upload, in one line: its status and its name (budget / division). The "אין הוצאות
// בתקציב זה" mark was taken off the page (decided 2026-12-31: a budget with no expenses still has a
// file to download and upload); the server still honors a mark, so it can come back if needed.
function ChecklistRow({ item, name }) {
  const done = item.received;
  return (
    <li className="py-1.5 flex items-center gap-2">
      <StatusMark done={done} />
      <span className={`flex-1 min-w-0 ${done ? "text-slate-500 line-through" : "text-slate-800 font-medium"}`}>
        {name}
      </span>
    </li>
  );
}

// One kind of file: bold title with its hint and "איך מורידים?" once, then a row per budget.
// A kind with a single, unnamed file shows its status in the title line itself.
function ChecklistGroup({ group, showSoftware }) {
  const allDone = group.items.every(i => i.received);
  const openItem = group.items.find(i => !i.received) || group.items[0];
  const single = group.items.length === 1 && !rowName(group.items[0]);
  const title = GROUP_TITLES[group.kind]
    ? `${GROUP_TITLES[group.kind]}${showSoftware && SOFTWARE_NAMES[group.financeSoftware] ? ` (${SOFTWARE_NAMES[group.financeSoftware]})` : ""}`
    : group.items[0].label;
  const guide = !allDone && hasDownloadGuide(openItem.guide) ? openItem.guide : null;

  return (
    <div className="py-2.5 border-b border-slate-100 last:border-b-0">
      <div className="flex items-start gap-2">
        {single && <StatusMark done={allDone} />}
        {/* The hint always sits to the left of the title (never under it); a long one wraps in its own place. */}
        <p className="flex-1 min-w-0 flex items-baseline gap-x-2">
          <span className={`${GROUP_TITLES[group.kind] ? "shrink-0" : "min-w-0"} font-bold ${allDone ? "text-slate-500" : "text-slate-800"} ${single && allDone ? "line-through" : ""}`}>{title}</span>
          {!allDone && openItem.hint && <span className="min-w-0 text-xs text-slate-500">{openItem.hint}</span>}
        </p>
        {guide && <HowToDownload guideKey={guide} />}
      </div>
      {/* A single, unnamed file shows its status in the title line itself. */}
      {!single && (
        <ul className="mt-1 text-sm">
          {group.items.map((item, i) => (
            <ChecklistRow key={item.item_key || i} item={item} name={rowName(item) || item.label} />
          ))}
        </ul>
      )}
    </div>
  );
}

function ChecklistArea({ title, groups, showSoftware }) {
  if (!groups.length) return null;
  return (
    <section className="border border-slate-200 rounded-2xl bg-white/70 overflow-hidden">
      <h4 className="px-4 py-2 bg-slate-100 text-sm font-bold text-slate-700">{title}</h4>
      <div className="px-4 text-sm">
        {groups.map(g => <ChecklistGroup key={g.key} group={g} showSoftware={showSoftware} />)}
      </div>
    </section>
  );
}

function Checklist({ items }) {
  const groups = groupItems(items);
  const finance = groups.filter(g => g.kind === "finance");
  const gefen = groups.filter(g => g.kind !== "finance");
  const softwares = [...new Set(finance.map(g => g.financeSoftware || ""))];
  const oneSoftware = softwares.length === 1 ? SOFTWARE_NAMES[softwares[0]] : null;
  return (
    <div className={`grid gap-3 items-start ${gefen.length && finance.length ? "md:grid-cols-2" : ""}`}>
      <ChecklistArea title="ממערכת גפן" groups={gefen} />
      <ChecklistArea title={oneSoftware ? `מ${oneSoftware}` : "מתוכנת הכספים"} groups={finance}
        showSoftware={!oneSoftware} />
    </div>
  );
}

function YearUploadSection({ apiBase, token, year, standalone, onResult, onUploaded, polling }) {
  const [pendingFiles, setPendingFiles] = useState([]);
  const [checking, setChecking] = useState(false);
  const [sending, setSending] = useState(false);
  const [review, setReview] = useState(null); // null | [{id, file, filename, kind, valid, reason, detectedYear, checking}]
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);
  const reviewRowId = useRef(0);
  const inputId = `upload-dropzone-${year.academic_year}`;

  function addFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    setPendingFiles(prev => {
      const existingKeys = new Set(prev.map(f => `${f.name}-${f.size}-${f.lastModified}`));
      const newOnes = files.filter(f => !existingKeys.has(`${f.name}-${f.size}-${f.lastModified}`));
      return [...prev, ...newOnes];
    });
  }

  function removePendingFile(index) {
    setPendingFiles(prev => prev.filter((_, i) => i !== index));
  }

  async function postFiles(filesToSend, commit) {
    const form = new FormData();
    form.append("academic_year", year.academic_year);
    form.append("commit", commit ? "true" : "false");
    filesToSend.forEach(f => form.append("files", f));
    return axios.post(`${apiBase}/${token}/files`, form, {
      headers: { "Content-Type": "multipart/form-data" },
      // Covers the upload itself too, which on a slow school connection can far exceed the
      // app-wide default.
      timeout: UPLOAD_TIMEOUT_MS,
    });
  }

  // The server answers per file, in the order sent, so rows are matched by position: file
  // names aren't unique (doch.xlsx).
  function toReviewRow(file, result) {
    return {
      id: ++reviewRowId.current,
      file,
      filename: file.name,
      kind: result?.kind,
      valid: !!result?.valid,
      reason: result?.reason || "לא הצלחנו לבדוק את הקובץ. נסו שוב.",
      status: result?.status || null,
      detectedYear: result?.detected_academic_year || null,
      checking: false,
    };
  }

  async function handleCheck() {
    if (!pendingFiles.length || checking) return;
    setChecking(true);
    try {
      const res = await postFiles(pendingFiles, false);
      const results = res.data.files || [];
      setReview(pendingFiles.map((file, i) => toReviewRow(file, results[i])));
    } catch (err) {
      onResult({ mode: "error", title: "הקבצים לא נבדקו", message: requestErrorMessage(err), received: [], rejected: [], missing: [] });
    } finally {
      setChecking(false);
    }
  }

  async function handleSwap(index, file) {
    // By row id, not index: another row may be removed while this one is being checked.
    const { id: rowId, file: oldFile } = review[index];
    setReview(prev => prev.map(r => (r.id === rowId ? { ...r, checking: true } : r)));
    try {
      const res = await postFiles([file], false);
      const newRow = toReviewRow(file, (res.data.files || [])[0]);
      setPendingFiles(prev => prev.map(f => (f === oldFile ? file : f)));
      setReview(prev => prev && prev.map(r => (r.id === rowId ? newRow : r)));
    } catch (err) {
      setReview(prev => prev && prev.map(r => (r.id === rowId ? { ...r, checking: false, swapError: requestErrorMessage(err) } : r)));
    }
  }

  function handleRemove(index) {
    const removed = review[index].file;
    const remaining = review.filter((_, i) => i !== index);
    setPendingFiles(prev => prev.filter(f => f !== removed));
    setReview(remaining.length ? remaining : null);
  }

  async function handleSend() {
    if (!review || sending) return;
    const filesToSend = review.filter(r => r.valid).map(r => r.file);
    if (!filesToSend.length) return;
    setSending(true);
    try {
      const res = await postFiles(filesToSend, true);
      const missing = (res.data.items || []).filter(i => !i.received).map(i => i.label);
      const rejected = res.data.rejected || [];
      const received = filesToSend.map(f => f.name).filter(name => !rejected.some(r => r.filename === name));
      onResult({
        mode: res.data.all_received ? "complete" : "partial",
        received, rejected, missing,
      });
      // Keep whatever wasn't saved so the user can retry or replace it; drop only what arrived.
      const results = res.data.files || [];
      const sent = new Set(filesToSend.filter((_, i) => results[i]?.valid));
      setPendingFiles(prev => prev.filter(f => !sent.has(f)));
      setReview(null);
      onUploaded();
    } catch (err) {
      setReview(null);
      onResult({ mode: "error", title: "הקבצים לא נשלחו", message: requestErrorMessage(err), received: [], rejected: [], missing: [] });
    } finally {
      setSending(false);
    }
  }

  function handleCancelReview() {
    setReview(null);
  }

  return (
    <div className={standalone ? "" : "border border-slate-200 rounded-2xl p-4 h-full"}>
      {!standalone && (
        <h2 className="text-base font-bold text-slate-800 mb-3 text-center">
          שנת לימודים {year.academic_year}
        </h2>
      )}

      <div className="bg-blue-50 border-2 border-blue-300 rounded-xl px-4 py-3 mb-4 text-center">
        <p className="text-base font-bold text-blue-900">
          יש להעלות קבצים של שנת הלימודים {year.academic_year} בלבד
        </p>
        {year.date_range_label && (
          <p className="text-xs text-blue-700 mt-0.5">{year.date_range_label}</p>
        )}
      </div>

      <div className="mb-4">
        <h3 className="text-sm font-semibold text-slate-700 mb-2">
          קבצי <b className="font-bold underline underline-offset-4 text-slate-900">האקסל</b> הנדרשים:
        </h3>
        <Checklist items={year.items} />
        {year.gefen_budgets_pending && polling && (
          <p role="status" aria-label="מעבד נתונים" className="text-xs text-blue-600 mt-2 flex items-center gap-1.5">
            <span aria-hidden="true" className="inline-block w-3 h-3 border-2 border-blue-400 border-t-transparent rounded-full animate-spin" />
            מעבד את הקבצים שהתקבלו — הרשימה תתעדכן בעוד כמה שניות
          </p>
        )}
      </div>

      <label htmlFor={inputId} className="sr-only">גרירת קבצים להעלאה — שנת לימודים {year.academic_year}</label>
      <div
        id={inputId}
        role="button"
        tabIndex={0}
        onClick={() => fileInputRef.current?.click()}
        onKeyDown={e => { if (e.key === "Enter" || e.key === " ") fileInputRef.current?.click(); }}
        onDragOver={e => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={e => { e.preventDefault(); setDragOver(false); addFiles(e.dataTransfer.files); }}
        className={`border-2 border-dashed rounded-2xl p-8 text-center cursor-pointer transition-colors mb-3 ${
          dragOver ? "border-blue-500 bg-blue-50" : "border-slate-300 bg-slate-50"
        }`}
      >
        <input
          ref={fileInputRef}
          type="file"
          multiple
          aria-label={`בחירת קבצים להעלאה — שנת לימודים ${year.academic_year}`}
          className="hidden"
          onChange={e => { addFiles(e.target.files); e.target.value = ""; }}
        />
        <p className="text-sm text-slate-500">
          גררו לכאן קבצים, או לחצו לבחירה
        </p>
      </div>
      <p className="text-xs text-slate-500 text-center -mt-1 mb-3">
        מעלים את קובצי האקסל המקוריים, כפי שהורדו, ללא שינויים.
      </p>

      {pendingFiles.length > 0 && (
        <div className="mb-4">
          <h3 className="text-sm font-semibold text-slate-700 mb-2">קבצים לשליחה:</h3>
          <ul className="text-sm space-y-1.5 mb-3">
            {pendingFiles.map((f, i) => (
              <li key={i} className="flex items-center justify-between gap-2 bg-slate-50 border border-slate-200 rounded-lg px-3 py-1.5">
                <span className="text-slate-700 truncate">{f.name}</span>
                <button type="button" onClick={() => removePendingFile(i)}
                  aria-label={`הסרת ${f.name} מרשימת השליחה`}
                  className="text-slate-400 hover:text-red-600 transition-colors flex-shrink-0 text-base leading-none">
                  ✕
                </button>
              </li>
            ))}
          </ul>
          <button type="button" onClick={handleCheck} disabled={checking}
            className="w-full py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors disabled:opacity-50">
            {checking ? "בודק..." : `בדיקת קבצים — שנת לימודים ${year.academic_year}`}
          </button>
        </div>
      )}

      {year.already_uploaded?.length > 0 && (
        <div>
          <h3 className="text-sm font-semibold text-slate-700 mb-2">קבצים שהועלו עד כה:</h3>
          <ul className="text-sm text-slate-500 list-disc pr-5 space-y-1">
            {year.already_uploaded.map((f, i) => <li key={i}>{f.original_filename}</li>)}
          </ul>
        </div>
      )}

      {review && (
        <FileReviewModal
          rows={review}
          academicYear={year.academic_year}
          sending={sending}
          onSend={handleSend}
          onSwap={handleSwap}
          onRemove={handleRemove}
          onCancel={handleCancelReview}
        />
      )}
    </div>
  );
}

// kind="meeting": the day-before link of a meeting (/upload/:token). kind="check": a "בקשת קבצים
// לבדיקה" sent from the school card's checks tab (/check-upload/:token) — same page and flow,
// its own API and wording (no meeting date; the link's end date instead).
export default function MeetingUploadPage({ kind = "meeting" }) {
  const { token } = useParams();
  const isCheck = kind === "check";
  const apiBase = isCheck ? "/public/check-upload" : "/public/meeting-upload";
  const [status, setStatus] = useState("loading"); // loading | invalid | expired | error | ready
  const [data, setData] = useState(null);
  const [resultModal, setResultModal] = useState(null);
  const pollsLeft = useRef(MAX_CHECKLIST_POLLS);

  function load() {
    axios.get(`${apiBase}/${token}`)
      .then(res => { setData(res.data); setStatus("ready"); })
      .catch(err => {
        const code = err?.response?.status;
        if (code === 410) setStatus("expired");
        else if (code === 404) setStatus("invalid");
        // A passing failure says nothing about the link. A page that's already showing keeps
        // showing (the next poll or send refreshes it) instead of claiming the link is broken.
        else setStatus(prev => (prev === "ready" ? prev : "error"));
      });
  }

  useEffect(() => { load(); }, [token]);

  // While a budget-classification background task is still running for any year
  // (gefen_budgets_pending), poll a few times so the checklist self-corrects without
  // the user needing to refresh manually — capped so a stuck task doesn't poll forever.
  useEffect(() => {
    const pending = (data?.years || []).some(y => y.gefen_budgets_pending);
    if (!pending || pollsLeft.current <= 0) return;
    pollsLeft.current -= 1;
    const timer = setTimeout(load, 3000);
    return () => clearTimeout(timer);
  }, [data, token]);

  function handleUploaded() {
    pollsLeft.current = MAX_CHECKLIST_POLLS;
    load();
  }

  const multiYear = (data?.years?.length || 0) > 1;

  return (
    <div dir="rtl" className="bg-scene min-h-screen flex items-center justify-center p-4">
      <div className="w-full anim-fade-up max-w-5xl">
        <div className="glass-card rounded-3xl px-8 py-10">
          <div className="flex justify-center mb-6">
            <img src={logoImg} alt="גפן AI לוגו" className="h-20 w-auto object-contain" />
          </div>

          {status === "loading" && (
            <p className="text-sm text-slate-500 text-center" role="status" aria-label="טוען">טוען...</p>
          )}

          {status === "invalid" && (
            <p className="text-sm text-red-600 text-center" role="alert">
              קישור לא תקין. אנא פנו ליועץ שלכם לקבלת קישור חדש.
            </p>
          )}

          {status === "expired" && (
            <p className="text-sm text-red-600 text-center" role="alert">
              פג תוקפו של קישור זה. אנא פנו ליועץ שלכם לקבלת קישור חדש.
            </p>
          )}

          {status === "error" && (
            <div className="text-center" role="alert">
              <p className="text-sm text-slate-700 mb-3">
                לא הצלחנו לטעון את הדף בגלל תקלה זמנית. הקישור שלכם תקין.
              </p>
              <button type="button" onClick={load}
                className="px-6 py-2.5 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors">
                נסו שוב
              </button>
            </div>
          )}

          {status === "ready" && data && (
            <>
              <h1 className="text-lg font-bold text-slate-800 mb-1 text-center">
                {isCheck ? "העלאת קבצים לבדיקה" : "העלאת קבצים לקראת הפגישה"}
              </h1>
              <p className="text-sm text-slate-500 mb-6 text-center">
                {isCheck
                  ? <>{data.school_name} · הקישור פתוח עד {data.expires_date}</>
                  : <>{data.school_name} · {formatDateDDMMYYYY(data.meeting_date)}</>}
              </p>

              {multiYear && (
                <p className="text-sm text-blue-700 bg-blue-50 border border-blue-200 rounded-lg px-4 py-2 mb-5 text-center">
                  לקראת הפגישה הזו מתבקשים קבצים עבור <b>{data.years.length} שנות לימוד שונות</b> — יש להעלות ולשלוח בנפרד עבור כל שנה, באזור המתאים לה למטה.
                </p>
              )}

              {/* Years one under the other: each one's checklist is already two areas wide. */}
              <div className={multiYear ? "flex flex-col gap-4" : ""}>
                {data.years.map(year => (
                  <YearUploadSection
                    key={year.academic_year}
                    apiBase={apiBase}
                    token={token}
                    year={year}
                    standalone={!multiYear}
                    onResult={setResultModal}
                    onUploaded={handleUploaded}
                    polling={pollsLeft.current > 0}
                  />
                ))}
              </div>
            </>
          )}

        </div>
      </div>

      {resultModal && (
        <UploadResultModal
          mode={resultModal.mode}
          title={resultModal.title}
          message={resultModal.message}
          received={resultModal.received}
          rejected={resultModal.rejected}
          missing={resultModal.missing}
          onClose={() => setResultModal(null)}
        />
      )}
    </div>
  );
}
