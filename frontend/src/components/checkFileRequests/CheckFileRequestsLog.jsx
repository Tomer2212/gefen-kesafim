import { Fragment, useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// "תיעוד בקשות" of "בקשת קבצים לבדיקה": every request sent to the school — who sent it, to whom,
// which files were asked, opened or not, what arrived — plus "בקש שוב את החסרים" and
// "הרץ בדיקה". `batchId` narrows it to one request (opened from a notification).

const JERUSALEM_FORMAT = new Intl.DateTimeFormat("he-IL", {
  timeZone: "Asia/Jerusalem", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit",
});

function formatDateTime(iso) {
  if (!iso) return "";
  const p = Object.fromEntries(JERUSALEM_FORMAT.formatToParts(new Date(iso)).map(x => [x.type, x.value]));
  return `${p.day}/${p.month}/${p.year} ${p.hour}:${p.minute}`;
}

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  return fallback;
}

function MessageStatus({ message }) {
  if (message.status === "failed") return <span className="font-semibold text-red-800">נכשלה</span>;
  if (message.status === "sending") return <span className="text-slate-600">בשליחה...</span>;
  if (message.opened_at) return <span className="font-semibold text-green-800">נפתחה ב-{formatDateTime(message.opened_at)}</span>;
  return <span className="text-slate-800">נשלחה</span>;
}

function BatchCard({ schoolId, batch, onChanged }) {
  const [busyId, setBusyId] = useState(null);
  const [notice, setNotice] = useState(null); // {kind: ok|error, text}
  const [expandedId, setExpandedId] = useState(null);
  const [running, setRunning] = useState(false);

  async function requestAgain(message) {
    setBusyId(message.id);
    setNotice(null);
    try {
      const { data } = await axios.post(`/schools/${schoolId}/check-file-requests/${message.id}/request-missing`);
      setNotice(data.failed
        ? { kind: "error", text: "שליחת הבקשה החוזרת נכשלה — נסו שוב" }
        : { kind: "ok", text: `נשלחה בקשה חוזרת ל${message.recipient_name || message.recipient_email}. נותרו החודש ${data.remaining}.` });
      await onChanged();
    } catch (err) {
      setNotice({ kind: "error", text: errorText(err, "שליחת הבקשה החוזרת נכשלה — נסו שוב") });
    } finally {
      setBusyId(null);
    }
  }

  async function runCheck() {
    setRunning(true);
    setNotice(null);
    try {
      await axios.post(`/analyze/check-file-requests/${batch.batch_id}/run-check`);
      setNotice({ kind: "ok", text: "הבדיקה הופעלה ורצה ברקע. כשתסתיים תקבלו התראה, והיא תופיע בטבלת הבדיקות." });
    } catch (err) {
      setNotice({ kind: "error", text: errorText(err, "הפעלת הבדיקה נכשלה — נסו שוב") });
    } finally {
      setRunning(false);
    }
  }

  async function download(file) {
    setNotice(null);
    try {
      const res = await axios.get(`/schools/${schoolId}/check-file-requests/files/${file.id}/download`, { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = file.filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setNotice({ kind: "error", text: "הורדת הקובץ נכשלה — נסו שוב" });
    }
  }

  return (
    <section className="rounded-xl border border-slate-200 p-4 flex flex-col gap-3" aria-label={`בקשה מ-${formatDateTime(batch.sent_at)}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm text-slate-800">
          <b>{formatDateTime(batch.sent_at)}</b> · נשלחה על ידי <b>{batch.sent_by_name || "—"}</b> · שנת לימודים {batch.academic_year}
        </p>
        {batch.can_run_check && (
          <button type="button" onClick={runCheck} disabled={running}
            className="text-sm px-3 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-50">
            {running ? "מפעיל..." : "הרץ בדיקה"}
          </button>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-sm border-collapse">
          <thead>
            <tr className="text-right text-slate-600 border-b border-slate-200">
              <th scope="col" className="py-1.5 px-2 font-semibold">נמען</th>
              <th scope="col" className="py-1.5 px-2 font-semibold">חטיבה</th>
              <th scope="col" className="py-1.5 px-2 font-semibold">קבצים שהתבקשו</th>
              <th scope="col" className="py-1.5 px-2 font-semibold">סטטוס</th>
              <th scope="col" className="py-1.5 px-2 font-semibold">הקישור פתוח עד</th>
              <th scope="col" className="py-1.5 px-2 font-semibold"><span className="sr-only">פעולות</span></th>
            </tr>
          </thead>
          <tbody>
            {batch.messages.map(m => (
              <Fragment key={m.id}>
                <tr className="border-b border-slate-100 align-top">
                  <td className="py-1.5 px-2">
                    <div className="font-medium text-slate-800">{m.recipient_name || m.recipient_email}</div>
                    <div className="text-xs text-slate-500">{m.recipient_role}</div>
                    <div className="text-xs text-slate-500" dir="ltr">{m.recipient_email}</div>
                    {m.message_type === "followup" && (
                      <div className="text-xs text-amber-800">בקשה חוזרת · {m.sent_by_name} · {formatDateTime(m.sent_at)}</div>
                    )}
                  </td>
                  <td className="py-1.5 px-2 text-slate-700">{m.division_label}</td>
                  <td className="py-1.5 px-2">
                    <ul className="text-slate-700">
                      {m.requested_items.map(label => (
                        <li key={label} className={m.missing_items.includes(label) ? "" : "text-green-800"}>
                          {m.missing_items.includes(label) ? "○" : "✓"} {label}
                        </li>
                      ))}
                    </ul>
                  </td>
                  <td className="py-1.5 px-2">
                    <MessageStatus message={m} />
                    {m.status === "failed" && m.error_message && (
                      <div className="text-xs text-red-700 break-all max-w-[12rem]" dir="ltr">{m.error_message}</div>
                    )}
                  </td>
                  <td className="py-1.5 px-2 text-slate-700 whitespace-nowrap">{formatDateTime(m.expires_at).split(" ")[0]}</td>
                  <td className="py-1.5 px-2">
                    <div className="flex flex-col items-start gap-1">
                      <button type="button" onClick={() => setExpandedId(expandedId === m.id ? null : m.id)}
                        aria-expanded={expandedId === m.id} className="text-xs text-blue-800 underline">
                        {expandedId === m.id ? "הסתר הודעה" : "הצג הודעה"}
                      </button>
                      {m.can_request_again && (
                        <button type="button" onClick={() => requestAgain(m)} disabled={busyId === m.id}
                          className="text-xs font-semibold text-blue-800 underline whitespace-nowrap disabled:opacity-50">
                          {busyId === m.id ? "שולח..." : "בקש שוב את החסרים"}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
                {expandedId === m.id && (
                  <tr className="border-b border-slate-100">
                    <td colSpan={6} className="p-2">
                      {m.subject && <div className="font-semibold text-slate-800 mb-2">נושא: {m.subject}</div>}
                      {/* sandbox + pointer-events: display only — the stored email holds a live upload link. */}
                      <iframe title={`תוכן ההודעה אל ${m.recipient_name || m.recipient_email}`} sandbox="" srcDoc={m.body_html}
                        className="w-full rounded-lg border border-slate-300 bg-white" style={{ height: 360, pointerEvents: "none" }} />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      <div className="text-sm flex flex-col gap-1">
        {batch.files.length > 0 ? (
          <div>
            <span className="font-semibold text-slate-800">קבצים שהתקבלו: </span>
            <span className="inline-flex flex-wrap gap-x-3 gap-y-1">
              {batch.files.map(f => (
                <button key={f.id} type="button" onClick={() => download(f)}
                  title={`הורדת ${f.filename}${f.uploaded_by ? ` · הועלה על ידי ${f.uploaded_by}` : ""} · ${formatDateTime(f.uploaded_at)}`}
                  aria-label={`הורדת ${f.type_label}: ${f.filename}`}
                  className="text-green-800 hover:underline">
                  {f.type_label}
                </button>
              ))}
            </span>
          </div>
        ) : (
          <p className="text-slate-500">עדיין לא התקבלו קבצים.</p>
        )}
        {batch.all_received
          ? <p className="font-semibold text-green-800">כל הקבצים שהתבקשו התקבלו ✓</p>
          : batch.missing_items.length > 0 && (
            <p className="text-red-800"><span className="font-semibold">חסרים: </span>{batch.missing_items.join(" · ")}</p>
          )}
        {(batch.no_expenses_items || []).length > 0 && (
          <p className="text-slate-700"><span className="font-semibold">בית הספר סימן שאין הוצאות: </span>{batch.no_expenses_items.join(" · ")}</p>
        )}
      </div>

      {notice && (
        <p role={notice.kind === "error" ? "alert" : "status"}
          className={`text-sm rounded-lg px-3 py-2 ${notice.kind === "error" ? "bg-red-50 text-red-800" : "bg-green-50 text-green-900"}`}>
          {notice.text}
        </p>
      )}
    </section>
  );
}

export function CheckFileRequestsList({ schoolId, academicYear, batchId }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  async function load() {
    setError("");
    try {
      const params = {};
      if (academicYear) params.academic_year = academicYear;
      if (batchId) params.batch_id = batchId;
      const res = await axios.get(`/schools/${schoolId}/check-file-requests`, { params });
      setData(res.data);
    } catch (err) {
      setError(errorText(err, "טעינת התיעוד נכשלה — נסו שוב"));
    }
  }

  useEffect(() => { load(); }, [schoolId, academicYear, batchId]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) {
    return (
      <div role="alert" className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2 flex items-center justify-between gap-2">
        <span>{error}</span>
        <button type="button" onClick={load} className="underline font-semibold">נסו שוב</button>
      </div>
    );
  }
  if (!data) return <p role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</p>;
  return (
    <div className="flex flex-col gap-3">
      {!batchId && (
        <p className="text-sm text-slate-600">נותרו החודש {data.remaining} מתוך {data.monthly_limit} בקשות לבית ספר זה.</p>
      )}
      {data.batches.length === 0
        ? <p className="text-sm text-slate-500">עדיין לא נשלחו בקשות קבצים לבדיקה{academicYear ? ` בשנת הלימודים ${academicYear}` : ""}.</p>
        : data.batches.map(b => <BatchCard key={b.batch_id} schoolId={schoolId} batch={b} onChanged={load} />)}
    </div>
  );
}

export default function CheckFileRequestsLog({ schoolId, schoolName, academicYear, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="check-file-requests-log-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-5xl max-h-[92vh] flex flex-col">
        <div className="flex items-start justify-between gap-3 px-6 pt-5 pb-3 border-b border-slate-200">
          <div>
            <h2 id="check-file-requests-log-title" className="text-lg font-bold text-slate-800">תיעוד בקשות קבצים לבדיקה</h2>
            <p className="text-sm text-slate-500">{schoolName} · שנת לימודים {academicYear}</p>
          </div>
          <button type="button" onClick={onClose} aria-label="סגירה"
            className="w-8 h-8 rounded-full hover:bg-slate-100 text-slate-500 text-lg leading-none">✕</button>
        </div>
        <div className="flex-1 overflow-y-auto px-6 py-4">
          <CheckFileRequestsList schoolId={schoolId} academicYear={academicYear} />
        </div>
      </div>
    </div>
  );
}
