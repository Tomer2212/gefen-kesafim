import { useCallback, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useSearchParams } from "react-router-dom";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { enterSupportOrg } from "../lib/supportMode";

// ניהול מערכת → "תקלות": every error report (backend error_reports.py), grouped by "the same
// error". A report shows everything the email had and more: the full console, the screenshot,
// the user's description + files, the check's stored files. ?report=<id> (the email's link)
// opens one report directly.

const STATUS_LABEL = { new: "חדשה", in_progress: "בטיפול", resolved: "טופלה" };
const STATUS_CLASS = {
  new: "bg-red-50 text-red-700 border-red-200",
  in_progress: "bg-amber-50 text-amber-700 border-amber-200",
  resolved: "bg-green-50 text-green-700 border-green-200",
};
const FILTERS = [["open", "פתוחות"], ["new", "חדשות"], ["in_progress", "בטיפול"], ["resolved", "טופלו"], ["all", "הכל"]];
const KIND_LABEL = {
  server_exception: "קריסת שרת", http: "בקשה נכשלה", network: "אין תשובה מהשרת", timeout: "השרת לא ענה בזמן",
  js: "שגיאת קוד בדפדפן", crash: "קריסת מסך", check_failed: "בדיקה נכשלה", check_interrupted: "בדיקה נקטעה",
};
const ROLE_LABEL = { owner: "בעלים", manager: "מנהל/ת", advisor: "יועץ/ת" };
const CRUMB_ICON = { click: "🖱", nav: "➡", req: "⇄", input: "⌨", error: "⛔" };

function fmt(ts) {
  if (!ts) return "—";
  const d = new Date(ts);
  return `${d.toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit", year: "2-digit" })} ${d.toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" })}`;
}

function StatusChip({ status }) {
  return (
    <span className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${STATUS_CLASS[status] || ""}`}>
      {STATUS_LABEL[status] || status}
    </span>
  );
}

function Pre({ children }) {
  return (
    <pre dir="ltr" className="text-left text-[11px] leading-snug bg-slate-50 border border-slate-200 rounded-lg p-2 whitespace-pre-wrap break-words max-h-96 overflow-auto">
      {children}
    </pre>
  );
}

function Rows({ rows }) {
  const shown = rows.filter(([, v]) => v !== undefined && v !== null && v !== "");
  if (!shown.length) return null;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {shown.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-slate-500 whitespace-nowrap">{k}</dt>
          <dd className="text-slate-800 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function Section({ title, children }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-bold text-slate-700">{title}</h3>
      {children}
    </section>
  );
}

function GroupStatusControl({ group, onChanged }) {
  const [status, setStatus] = useState(group.status);
  const [note, setNote] = useState(group.support_note || "");
  const [confirmResolve, setConfirmResolve] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => { setStatus(group.status); setNote(group.support_note || ""); }, [group.id, group.status, group.support_note]);

  async function save(nextStatus) {
    setSaving(true);
    setMessage("");
    try {
      const { data } = await axios.patch(`/support-errors/groups/${group.id}`, { status: nextStatus, support_note: note });
      setConfirmResolve(false);
      setMessage(nextStatus === "resolved" && data.notified ? `נשמר — ${data.notified} משתמשים קיבלו הודעה שהתקלה טופלה` : "נשמר");
      onChanged?.({ ...group, status: nextStatus, support_note: note });
    } catch (err) {
      setMessage(err.response?.data?.detail || "השמירה נכשלה");
    } finally {
      setSaving(false);
    }
  }

  const sid = `group-status-${group.id}`;
  const nid = `group-note-${group.id}`;
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
      <div className="flex items-center gap-2 flex-wrap">
        <label htmlFor={sid} className="text-sm text-slate-600">סטטוס התקלה:</label>
        <select id={sid} value={status} onChange={e => setStatus(e.target.value)} className="input-field text-sm py-1 w-auto">
          {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <button type="button" disabled={saving}
                onClick={() => (status === "resolved" && group.status !== "resolved" ? setConfirmResolve(true) : save(status))}
                className="rounded-lg bg-blue-600 text-white text-sm font-semibold px-3 py-1 hover:bg-blue-700 disabled:opacity-50">
          שמור
        </button>
        {message && <span role="status" className="text-xs text-slate-600">{message}</span>}
      </div>
      <label htmlFor={nid} className="text-xs text-slate-500">הערת צוות התמיכה (פנימית)</label>
      <textarea id={nid} rows={2} value={note} onChange={e => setNote(e.target.value)}
                className="input-field text-sm" placeholder="מה נמצא, מה תוקן, באיזו גרסה..." />
      {confirmResolve && (
        <div role="alertdialog" aria-labelledby={`${sid}-confirm`} className="rounded-lg border border-green-200 bg-green-50 p-3 flex flex-col gap-2">
          <p id={`${sid}-confirm`} className="text-sm text-green-800">
            סימון "טופלה" ישלח הודעה בפעמון לכל המשתמשים שראו את התקלה ב-14 הימים האחרונים. אם היא תחזור — יישלח מייל חדש.
          </p>
          <div className="flex gap-2">
            <button type="button" onClick={() => setConfirmResolve(false)} className="rounded-lg border border-slate-300 bg-white text-sm px-3 py-1">ביטול</button>
            <button type="button" onClick={() => save("resolved")} disabled={saving}
                    className="rounded-lg bg-green-600 text-white text-sm font-semibold px-3 py-1 hover:bg-green-700 disabled:opacity-50">
              סמן כטופלה ועדכן את המשתמשים
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function ReportDetail({ reportId, onClose, onGroupChanged }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const { ref, handleKeyDown } = useFocusTrap(onClose);

  useEffect(() => {
    let cancelled = false;
    setData(null);
    setError("");
    axios.get(`/support-errors/reports/${reportId}`)
      .then(r => { if (!cancelled) setData(r.data); })
      .catch(err => { if (!cancelled) setError(err.response?.data?.detail || "טעינת הדיווח נכשלה"); });
    return () => { cancelled = true; };
  }, [reportId]);

  const r = data?.report;
  const ctx = r?.context || {};
  const http = r?.http || {};
  const check = ctx.check || {};
  const crumbs = r?.breadcrumbs || [];
  const end = crumbs.length ? crumbs[crumbs.length - 1].t : 0;

  return createPortal(
    <div dir="rtl" className="fixed inset-0 z-[60] bg-slate-900/40 flex items-center justify-center p-3">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="report-detail-title" onKeyDown={handleKeyDown}
           className="bg-white rounded-2xl shadow-2xl w-full max-w-5xl max-h-[94vh] overflow-y-auto p-5 flex flex-col gap-5">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="report-detail-title" className="text-lg font-bold text-slate-800">{data?.group?.title || "דיווח תקלה"}</h2>
            {r && (
              <p className="text-sm text-slate-500 mt-0.5">
                {fmt(r.created_at)} · {data.user?.full_name || "משתמש לא מזוהה"} · {data.org?.name || "—"} · {r.route_label || "—"}
              </p>
            )}
          </div>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-700 text-xl px-2">
            <span aria-hidden="true">✕</span>
          </button>
        </div>

        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        {!data && !error && <div role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</div>}

        {r && (
          <>
            <div className="flex gap-2 flex-wrap">
              {data.org?.id && (
                <button type="button" onClick={() => enterSupportOrg(data.org.id).catch(() => {})}
                        className="rounded-lg bg-slate-800 text-white text-sm font-semibold px-3 py-1.5 hover:bg-slate-900">
                  כניסה במצב תמיכה לארגון {data.org.name}
                </button>
              )}
              {data.user?.email && (
                <a href={`mailto:${data.user.email}`} className="rounded-lg border border-slate-300 text-sm px-3 py-1.5 hover:bg-slate-50">✉ {data.user.email}</a>
              )}
              {data.user?.work_phone && (
                <a href={`tel:${data.user.work_phone}`} className="rounded-lg border border-slate-300 text-sm px-3 py-1.5 hover:bg-slate-50">☎ {data.user.work_phone}</a>
              )}
            </div>

            {data.group && <GroupStatusControl group={data.group} onChanged={onGroupChanged} />}

            {(r.user_note || r.user_files?.length > 0) && (
              <Section title="✍ מה המשתמש כתב">
                {r.user_note && <div className="whitespace-pre-wrap rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm">{r.user_note}</div>}
                {r.user_files?.length > 0 && (
                  <ul className="flex gap-3 flex-wrap">
                    {r.user_files.map((f, i) => (
                      <li key={i}>
                        {f.mime?.startsWith("image/") && f.url
                          ? <a href={f.url} target="_blank" rel="noreferrer"><img src={f.url} alt={f.name} className="h-28 rounded-lg border border-slate-200" /></a>
                          : <a href={f.url} target="_blank" rel="noreferrer" className="text-sm text-blue-700 underline">📄 {f.name}</a>}
                      </li>
                    ))}
                  </ul>
                )}
              </Section>
            )}

            {r.screenshot_url && (
              <Section title="📷 המסך ברגע התקלה">
                <a href={r.screenshot_url} target="_blank" rel="noreferrer">
                  <img src={r.screenshot_url} alt="צילום המסך של המשתמש ברגע התקלה" className="max-h-[420px] rounded-lg border border-slate-200" />
                </a>
              </Section>
            )}

            <Section title="מי ואיפה">
              <Rows rows={[
                ["משתמש", data.user?.full_name], ["תפקיד", ROLE_LABEL[data.user?.role] || data.user?.role],
                ["ארגון", data.org?.name], ["מצב תמיכה", ctx.support_org ? "כן — מנהל מערכת בתוך הארגון" : undefined],
                ["סוג", KIND_LABEL[r.kind] || r.kind], ["מסך", r.route_label], ["כתובת", r.url],
                ["חלונות פתוחים", (ctx.open_dialogs || []).join(" · ") || undefined],
                ["בית ספר", data.school?.name ? `${data.school.name} ${data.school.symbol || ""}` : undefined],
                ["ראה/תה את התקלה", r.user_visible ? "כן" : "לא (ברקע)"],
              ]} />
            </Section>

            <Section title="השגיאה">
              <Rows rows={[
                ["הודעה שהוצגה", ctx.shown_message], ["הודעת השגיאה", r.message],
                ["בקשה", http.method ? `${http.method} ${http.path || ""}` : undefined], ["פרמטרים", http.params],
                ["סטטוס", http.status], ["משך", http.duration_ms ? `${http.duration_ms} ms` : undefined],
                ["תשובת השרת", http.detail], ["נשלח לשרת", http.request_body], ["מזהה בקשה", http.request_id],
              ]} />
            </Section>

            {Object.keys(check).length > 0 && (
              <Section title="הבדיקה">
                <Rows rows={[
                  ["מזהה ריצה", check.run_id], ["שנה", check.academic_year], ["שגיאה", check.error], ["קוד שגיאה", check.error_code],
                ]} />
                {r.check_files?.length > 0 && (
                  <ul className="flex gap-3 flex-wrap text-sm">
                    {r.check_files.map((f, i) => (
                      <li key={i}>{f.url ? <a href={f.url} className="text-blue-700 underline">⬇ {f.name}</a> : f.name}</li>
                    ))}
                  </ul>
                )}
              </Section>
            )}

            {crumbs.length > 0 && (
              <Section title="מה המשתמש עשה ממש לפני">
                <ol className="text-sm flex flex-col gap-0.5">
                  {crumbs.map((c, i) => (
                    <li key={i} className="flex gap-2">
                      <span className="text-slate-400 w-16 shrink-0 tabular-nums">{end && c.t ? `-${Math.max(0, Math.round((end - c.t) / 1000))} שנ'` : ""}</span>
                      <span aria-hidden="true">{CRUMB_ICON[c.type] || "•"}</span>
                      <span className="break-words">{c.text}</span>
                    </li>
                  ))}
                </ol>
              </Section>
            )}

            {r.server_traceback && <Section title="Traceback מהשרת"><Pre>{r.server_traceback}</Pre></Section>}
            {r.stack && <Section title="Stack מהדפדפן"><Pre>{r.stack}</Pre></Section>}
            {r.console?.length > 0 && (
              <Section title={`קונסול (${r.console.length} שורות)`}>
                <Pre>{r.console.map(l => `[${l.level}] ${l.text}`).join("\n")}</Pre>
              </Section>
            )}

            <Section title="סביבה">
              <Rows rows={[
                ["דפדפן", ctx.browser], ["מערכת הפעלה", ctx.os], ["מסך", ctx.screen], ["גרסת האתר", ctx.app_version],
                ["לשונית ישנה", ctx.stale_version ? "כן — נפתחה לפני העלאת גרסה חדשה" : undefined],
                ["מחובר לאינטרנט", ctx.online === false ? "לא" : ctx.online ? "כן" : undefined],
              ]} />
            </Section>
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}

function GroupReports({ group, onOpenReport, onGroupChanged }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    axios.get(`/support-errors/groups/${group.id}`)
      .then(r => setData(r.data))
      .catch(err => setError(err.response?.data?.detail || "הטעינה נכשלה"));
  }, [group.id]);

  if (error) return <p role="alert" className="text-sm text-red-600 p-3">{error}</p>;
  if (!data) return <p role="status" aria-label="טוען" className="text-sm text-slate-500 p-3">טוען...</p>;
  return (
    <div className="flex flex-col gap-3 p-3">
      <GroupStatusControl group={data.group} onChanged={onGroupChanged} />
      <table className="w-full text-sm">
        <thead>
          <tr className="text-xs text-slate-500 text-right">
            <th scope="col" className="py-1 font-semibold">מתי</th>
            <th scope="col" className="py-1 font-semibold">משתמש</th>
            <th scope="col" className="py-1 font-semibold">ארגון</th>
            <th scope="col" className="py-1 font-semibold">מסך</th>
            <th scope="col" className="py-1 font-semibold">פרטים</th>
          </tr>
        </thead>
        <tbody>
          {data.reports.map(r => (
            <tr key={r.id} className="border-t border-slate-100 hover:bg-blue-50 cursor-pointer" onClick={() => onOpenReport(r.id)}>
              <td className="py-1.5">
                <button type="button" onClick={(e) => { e.stopPropagation(); onOpenReport(r.id); }} className="text-blue-700 hover:underline">
                  {fmt(r.created_at)}
                </button>
              </td>
              <td className="py-1.5">{r.user_name || "—"}</td>
              <td className="py-1.5">{r.org_name || "—"}</td>
              <td className="py-1.5">{r.route_label || "—"}</td>
              <td className="py-1.5 whitespace-nowrap">
                {r.user_visible ? <span title="המשתמש ראה את התקלה">👁</span> : null}
                {r.has_screenshot ? <span title="יש צילום מסך"> 📷</span> : null}
                {r.has_note ? <span title="המשתמש כתב מה קרה"> ✍</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const SOURCE_LABEL = { server: "שרת", frontend: "דפדפן", check: "בדיקה" };

function GroupRow({ group: g, expanded, onToggle, onOpenReport, onGroupChanged }) {
  return (
    <>
      <tr className="border-t border-slate-100 hover:bg-blue-50/50 cursor-pointer align-top" onClick={onToggle}>
        <td className="px-3 py-2 whitespace-nowrap"><StatusChip status={g.status} /></td>
        <td className="px-3 py-2 font-semibold text-slate-800 break-words min-w-[16rem]">{g.title}</td>
        <td className="px-3 py-2 whitespace-nowrap">{SOURCE_LABEL[g.source] || g.source || "—"}</td>
        <td className="px-3 py-2 tabular-nums">{g.count}</td>
        <td className="px-3 py-2 tabular-nums">{g.users_count}</td>
        <td className="px-3 py-2">{(g.org_names || []).join(", ") || "—"}</td>
        <td className="px-3 py-2 whitespace-nowrap">{fmt(g.first_seen)}</td>
        <td className="px-3 py-2 whitespace-nowrap">{fmt(g.last_seen)}</td>
        <td className="px-3 py-2">
          <button type="button" onClick={(e) => { e.stopPropagation(); onToggle(); }} aria-expanded={expanded}
                  aria-label={expanded ? "סגור פירוט" : "הצג מופעים"} className="text-slate-400 hover:text-slate-700">
            <span aria-hidden="true">{expanded ? "▲" : "▼"}</span>
          </button>
        </td>
      </tr>
      {expanded && (
        <tr className="bg-slate-50/50">
          <td colSpan={9}><GroupReports group={g} onOpenReport={onOpenReport} onGroupChanged={onGroupChanged} /></td>
        </tr>
      )}
    </>
  );
}

export default function SupportErrorsPanel() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [groups, setGroups] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("open");
  const [expanded, setExpanded] = useState(null);
  const openReportId = searchParams.get("report");

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    axios.get("/support-errors/groups", { params: { days: 90 } })
      .then(r => setGroups(r.data.groups || []))
      .catch(err => setError(err.response?.data?.detail || "טעינת התקלות נכשלה"))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  const shown = useMemo(() => groups.filter(g =>
    filter === "all" ? true : filter === "open" ? g.status !== "resolved" : g.status === filter), [groups, filter]);

  function openReport(id) {
    const next = new URLSearchParams(searchParams);
    next.set("report", id);
    setSearchParams(next, { replace: true });
  }

  function closeReport() {
    const next = new URLSearchParams(searchParams);
    next.delete("report");
    setSearchParams(next, { replace: true });
  }

  function groupChanged(g) {
    setGroups(prev => prev.map(x => (x.id === g.id ? { ...x, status: g.status, support_note: g.support_note } : x)));
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm text-slate-600">
          כל תקלה אמיתית שמשתמש נתקל בה. המופע הראשון של כל תקלה נשלח במייל ל-support@gefenai.co.il, וחזרות נשלחות כסיכום שעתי.
        </p>
        <button type="button" onClick={load} className="rounded-lg border border-slate-300 text-sm px-3 py-1.5 hover:bg-slate-50">רענן</button>
      </div>
      <div role="tablist" aria-label="סינון תקלות לפי סטטוס" className="flex gap-1 flex-wrap">
        {FILTERS.map(([key, label]) => (
          <button key={key} role="tab" aria-selected={filter === key} onClick={() => setFilter(key)}
                  className={`px-3 py-1 rounded-full text-sm border ${filter === key ? "bg-blue-600 text-white border-blue-600" : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50"}`}>
            {label}
          </button>
        ))}
      </div>

      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      <div className="bg-white rounded-2xl border border-slate-100 shadow-sm overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-slate-500 text-right bg-slate-50 border-b border-slate-100">
              <th scope="col" className="px-3 py-2 font-semibold">סטטוס</th>
              <th scope="col" className="px-3 py-2 font-semibold">תקלה</th>
              <th scope="col" className="px-3 py-2 font-semibold">מקור</th>
              <th scope="col" className="px-3 py-2 font-semibold">מופעים</th>
              <th scope="col" className="px-3 py-2 font-semibold">משתמשים</th>
              <th scope="col" className="px-3 py-2 font-semibold">ארגונים</th>
              <th scope="col" className="px-3 py-2 font-semibold">לראשונה</th>
              <th scope="col" className="px-3 py-2 font-semibold">לאחרונה</th>
              <th scope="col" className="px-3 py-2 font-semibold"><span className="sr-only">פירוט</span></th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={9}>
                <div role="status" aria-label="טוען תקלות" className="text-sm text-slate-500 py-10 text-center">טוען...</div>
              </td></tr>
            ) : shown.length === 0 ? (
              <tr><td colSpan={9} className="text-center py-12 text-slate-400 text-sm">
                {error ? "לא ניתן להציג את התקלות כרגע — נסה לרענן" : "אין תקלות להצגה 🎉"}
              </td></tr>
            ) : shown.map(g => (
              <GroupRow key={g.id} group={g} expanded={expanded === g.id}
                        onToggle={() => setExpanded(expanded === g.id ? null : g.id)}
                        onOpenReport={openReport} onGroupChanged={groupChanged} />
            ))}
          </tbody>
        </table>
      </div>
      {openReportId && <ReportDetail reportId={openReportId} onClose={closeReport} onGroupChanged={groupChanged} />}
    </div>
  );
}
