import { useEffect, useState } from "react";
import axios from "axios";
import { AddBlockedDateForm, formatRange, scopeFieldLabel } from "../meetings/BlockedDatesModal";
import WorkHoursPanel from "../workHours/WorkHoursPanel";
import DirectStyleDateInput from "../tasks/DirectStyleDateInput";
import { formatDateDMY } from "../tasks/taskShared";

// "פרטים טכניים" of the round setup's first step (under its dates): the org's blocked dates inside
// the round's dates (POST /rounds/blocked-dates-preview; add / delete through the existing
// /schools/blocked-dates) and the org's working hours (WorkHoursPanel — a change there is the org's,
// for every link). The round's schools aren't known yet here, so how many of them each date blocks
// is told in the summary step. "הבא" waits for "בדקתי…" (confirmed).
// CalendarSection ("יומני היועצים") is shown in the "יועצים" step, where the round's advisors are known:
// are their calendars surely up to date? If not sure, a "סמן כבוצע" person task can go to them at
// once (POST /person-tasks/, users mode, checkbox) — optional. calendar = {answer, taskId}, in the draft.

// onHoursDirty(bool): the hours are being edited and not saved yet — "הבא" waits for them.
// The round setup's boxes: a black rounded frame around each area (like "אפיון הפגישות").
const BOX = "rounded-2xl border border-black p-4 flex flex-col gap-3";

export default function RoundBlockedHoursStep({ startDate, endDate, schoolIds = [], confirmed, setConfirmed, onInfo, onHoursDirty, showCounts = true }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [adding, setAdding] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [busy, setBusy] = useState(false);
  const [hoursDirty, setHoursDirty] = useState(false);
  const key = JSON.stringify([startDate, endDate, schoolIds]);

  useEffect(() => {
    let stale = false;
    setError("");
    axios.post("/rounds/blocked-dates-preview", { start_date: startDate, end_date: endDate, school_ids: schoolIds })
      .then(r => { if (!stale) { setData(r.data); onInfo?.({ blocked: r.data.rules.length }); } })
      .catch(() => { if (!stale) setError("טעינת התאריכים החסומים נכשלה."); });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, reload]);

  async function remove(id) {
    setBusy(true);
    try {
      await axios.delete(`/schools/blocked-dates/${id}`);
      setConfirmDelete(null);
      setReload(n => n + 1);
    } catch {
      setError("המחיקה נכשלה. נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="rb-blocked" className={BOX}>
        <h3 id="rb-blocked" className="text-base font-bold text-slate-800">תאריכים חסומים בתאריכי הסבב</h3>
        <p className="text-slate-700">בתאריך חסום בתי הספר לא יוכלו לקבוע פגישה (למשל חג או יום חופש). בדקו שלא חסר כאן יום, ושאין יום מיותר.</p>
        {error && <p role="alert" className="text-red-700 bg-red-50 rounded-lg px-3 py-2">{error} <button type="button" className="underline" onClick={() => setReload(n => n + 1)}>לנסות שוב</button></p>}
        {!data && !error && <p role="status" aria-label="טוען" className="text-slate-500">טוען...</p>}
        {data && (data.rules.length ? (
          <table className="w-full text-sm border-collapse [&_th]:border [&_td]:border [&_th]:border-slate-200 [&_td]:border-slate-200">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th scope="col" className="text-right px-3 py-2">תאריכים</th>
                <th scope="col" className="text-right px-3 py-2">סיבה</th>
                <th scope="col" className="text-right px-3 py-2">חסום ל</th>
                {showCounts && <th scope="col" className="text-right px-3 py-2">בתי ספר בסבב</th>}
                <th scope="col" className="px-3 py-2"><span className="sr-only">פעולות</span></th>
              </tr>
            </thead>
            <tbody>
              {data.rules.map(r => (
                <tr key={r.id}>
                  <th scope="row" className="text-right font-medium px-3 py-2 whitespace-nowrap"><span dir="ltr" className="inline-block">{formatRange(r.start_date, r.end_date)}</span></th>
                  <td className="px-3 py-2">{r.reason}</td>
                  <td className="px-3 py-2">{r.scope_field ? `${scopeFieldLabel(r.scope_field)}: ${(r.scope_values || []).join(", ")}` : "כל בתי הספר"}</td>
                  {showCounts && <td className="px-3 py-2">{r.affected === 0 ? "אף אחד" : r.affected === data.schools ? `כולם (${r.affected})` : r.affected}</td>}
                  <td className="px-3 py-2 text-left whitespace-nowrap">
                    {confirmDelete === r.id ? (
                      <span className="inline-flex items-center gap-2">
                        <span>למחוק? בתי ספר יוכלו לקבוע בתאריכים האלה.</span>
                        <button type="button" disabled={busy} onClick={() => remove(r.id)} className="px-2 py-0.5 rounded border border-red-500 text-red-700 bg-white">כן, למחוק</button>
                        <button type="button" onClick={() => setConfirmDelete(null)} className="px-2 py-0.5 rounded border border-slate-400 bg-white">לא</button>
                      </span>
                    ) : (
                      <button type="button" onClick={() => setConfirmDelete(r.id)} aria-label={`מחיקת התאריך החסום ${formatRange(r.start_date, r.end_date)}`}
                        className="text-slate-500 hover:text-red-600">✕</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="text-slate-700">אין תאריכים חסומים בתאריכי הסבב.</p>)}
        {data && (adding ? (
          <AddBlockedDateForm schools={data.school_fields} onCancel={() => setAdding(false)}
            onCreated={() => { setAdding(false); setReload(n => n + 1); }} />
        ) : (
          <button type="button" onClick={() => setAdding(true)} className="self-start text-sm px-3 py-1.5 rounded-lg border border-blue-600 text-blue-700 bg-white hover:bg-blue-50">+ הוספת תאריך חסום</button>
        ))}
      </section>

      <section aria-labelledby="rb-hours" className={BOX}>
        <h3 id="rb-hours" className="text-base font-bold text-slate-800">שעות עבודה</h3>
        <WorkHoursPanel idPrefix="round-wh" alwaysOpen onLoaded={d => onInfo?.({ hours: d })} onSaved={d => onInfo?.({ hours: d })}
          onDirty={d => { setHoursDirty(d); onHoursDirty?.(d); }}
          note="בתי הספר יוכלו לקבוע פגישה עם יועץ רק בימים ובשעות האלה. שינוי כאן משנה את שעות העבודה של כל הארגון, בכל הקישורים לקביעת פגישות." />
      </section>

      {hoursDirty && (
        <p role="status" className="text-amber-800 bg-amber-50 rounded-lg px-3 py-2">⚠ יש שינויים בשעות העבודה שלא נשמרו. לחצו "שמור שינויים" או "ביטול" כדי להמשיך.</p>
      )}
      <label className={`flex items-center gap-2 font-semibold bg-blue-50 border border-blue-200 rounded-lg px-3 py-2 ${hoursDirty ? "text-slate-500" : "text-slate-900"}`}>
        <input type="checkbox" checked={!!confirmed && !hoursDirty} disabled={hoursDirty} onChange={e => setConfirmed(e.target.checked)} className="accent-blue-600" />
        בדקתי את התאריכים החסומים ואת שעות העבודה
      </label>
    </div>
  );
}

function inDays(n) {
  const d = new Date();
  d.setDate(d.getDate() + n);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// "יומני היועצים" — a question, and (only when not sure) an optional task to the advisors.
export function CalendarSection({ roundName, startDate, endDate, advisors, calendar, setCalendar }) {
  const assignable = advisors.filter(a => !a.cantAssign);
  const [picked, setPicked] = useState(() => new Set(assignable.map(a => a.id)));
  const [due, setDue] = useState(() => inDays(3));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [task, setTask] = useState(null); // the created task with its targets (who marked it done)
  const advisorKey = assignable.map(a => a.id).join(",");
  useEffect(() => { setPicked(new Set(assignable.map(a => a.id))); }, [advisorKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!calendar.taskId) return;
    axios.get(`/person-tasks/${calendar.taskId}`).then(r => setTask(r.data)).catch(() => {});
  }, [calendar.taskId]);

  const range = `${formatDateDMY(startDate)}–${formatDateDMY(endDate)}`;
  async function create() {
    setBusy(true);
    setError("");
    try {
      const r = await axios.post("/person-tasks/", {
        name: `לעדכן את היומן לקראת ${roundName || "סבב הפגישות"}`,
        description: `בדקו שהיומן שלכם ב-Outlook מעודכן בין ${formatDateDMY(startDate)} ל-${formatDateDMY(endDate)}: חופשות, השתלמויות ופגישות אחרות. בתי הספר יקבעו פגישות רק בזמנים שפנויים ביומן.`,
        due_date: due || null, urgency: 2, assignment_mode: "users", target_user_ids: [...picked],
        success_metric: { kind: "checkbox", label: "היומן שלי מעודכן" },
      });
      setCalendar(c => ({ ...c, taskId: r.data.id, taskCount: picked.size }));
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "יצירת המשימה נכשלה. נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  const done = new Set((task?.targets || []).filter(t => t.completed).flatMap(t => t.assignee_ids || []));
  const nameOf = id => advisors.find(a => a.id === id)?.name || task?.targets?.find(t => (t.assignee_ids || []).includes(id))?.assignee_names?.[0] || "יועץ";
  const taskIds = [...new Set((task?.targets || []).flatMap(t => t.assignee_ids || []))];

  return (
    <section aria-labelledby="rb-calendar" className="flex flex-col gap-3">
      <h3 id="rb-calendar" className="text-base font-bold text-slate-800">יומני היועצים</h3>
      <fieldset className="flex flex-col gap-2">
        <legend className="text-slate-800">
          היומנים של היועצים מעודכנים בוודאות לכל תאריכי הסבב (<span dir="ltr" className="inline-block">{range}</span>), כולל חופשות, השתלמויות ופגישות אחרות?
        </legend>
        <p className="text-sm text-slate-600">בתי הספר יקבעו פגישות רק בזמנים שפנויים ביומן. אם יומן לא מעודכן, בית ספר עלול לקבוע על זמן שבפועל תפוס.</p>
        <div className="flex flex-wrap gap-2">
          {[["yes", "כן, בוודאות"], ["unsure", "לא בטוח"]].map(([v, label]) => (
            <button key={v} type="button" aria-pressed={calendar.answer === v} onClick={() => setCalendar(c => ({ ...c, answer: v }))}
              className={`px-4 py-1.5 rounded-lg border-2 ${calendar.answer === v ? "border-blue-600 bg-blue-50 font-bold text-blue-900" : "border-slate-300 bg-white text-slate-700"}`}>
              {label}
            </button>
          ))}
        </div>
      </fieldset>

      {calendar.answer === "unsure" && (calendar.taskId ? (
        <div className="rounded-xl border border-emerald-300 bg-emerald-50 px-4 py-3 flex flex-col gap-2">
          <p role="status" className="font-semibold text-emerald-900">
            ✓ נשלחה משימה ל{(calendar.taskCount || taskIds.length) === 1 ? "יועץ אחד" : `־${calendar.taskCount || taskIds.length} יועצים`}: לעדכן את היומן ולסמן "בוצע".
          </p>
          {task && (
            <ul className="text-sm flex flex-wrap gap-x-4 gap-y-1">
              {taskIds.map(id => (
                <li key={id} className={done.has(id) ? "text-emerald-800" : "text-slate-700"}>{done.has(id) ? "✓" : "○"} {nameOf(id)}{done.has(id) ? " — סומן כבוצע" : " — עוד לא"}</li>
              ))}
            </ul>
          )}
          <a href="/admin?tab=tasks&subtab=users" target="_blank" rel="noreferrer" className="text-sm text-blue-700 underline self-start">למעקב בניהול ← משימות ← יועצים (נפתח בלשונית חדשה)</a>
        </div>
      ) : (
        <div className="rounded-xl border border-slate-200 bg-white px-4 py-3 flex flex-col gap-3">
          <p className="text-slate-800">
            אפשר לשלוח ליועצים משימה באזור האישי: "לעדכן את היומן", עם כפתור "סמן כבוצע". כאן תראו מי כבר עדכן. זה לא חובה — אפשר להמשיך גם בלי.
          </p>
          {advisors.length === 0 ? <p className="text-sm text-slate-600">לבתי הספר בסבב אין יועצים מלווים בכרטיס.</p> : (
            <fieldset className="flex flex-col gap-1">
              <legend className="text-sm text-slate-700 mb-1">למי לשלוח (היועצים המלווים של בתי הספר בסבב — אפשר להוריד מי שלא צריך):</legend>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                {advisors.map(a => (
                  <label key={a.id} className={`flex items-center gap-1.5 text-sm ${a.cantAssign ? "text-slate-400" : ""}`}
                    title={a.cantAssign ? "רק הבעלים יכולים לשלוח משימה לבעלים" : undefined}>
                    <input type="checkbox" checked={picked.has(a.id)} disabled={a.cantAssign} className="accent-blue-600"
                      onChange={() => setPicked(prev => { const n = new Set(prev); n.has(a.id) ? n.delete(a.id) : n.add(a.id); return n; })} />
                    {a.name}{a.cantAssign && " (בעלים — אי אפשר לשלוח)"}
                  </label>
                ))}
              </div>
            </fieldset>
          )}
          <span className="flex flex-wrap items-end gap-3">
            <span className="flex flex-col gap-0.5">
              <label htmlFor="rb-cal-due" className="text-sm text-slate-700">עד מתי לעדכן</label>
              <DirectStyleDateInput id="rb-cal-due" value={due} onChange={setDue} />
            </span>
            <button type="button" disabled={busy || picked.size === 0} onClick={create}
              className="text-sm px-4 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-40">
              {busy ? "שולח..." : `צור משימה ל${picked.size === 1 ? "יועץ אחד" : `־${picked.size} יועצים`}`}
            </button>
          </span>
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        </div>
      ))}
    </section>
  );
}
