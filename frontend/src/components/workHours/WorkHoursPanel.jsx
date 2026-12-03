import { useEffect, useState } from "react";
import axios from "axios";

// "שעות עבודה לקביעת פגישות" — the org's working week and per-advisor overrides
// (organizations.work_hours, backend/work_hours.py). A school can book a meeting with an advisor
// only inside their hours: every booking link follows them. Shared by ניהול → הגדרות and the
// round setup's "תאריכים חסומים ושעות עבודה" step. Opens for reading; nothing is saved until
// "שמור שינויים" (GET/PUT /org-settings/work-hours; editing needs can_edit_org_settings).
// value shape: {days: {"0": ["08:00","16:00"], …}, advisors: {id: {...}}} — "0" = Sunday.

export const DAY_NAMES = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];
const TIMES = Array.from({ length: 33 }, (_, i) => {
  const m = 6 * 60 + i * 30; // 06:00 … 22:00
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
});
const DEFAULT_DAYS = { 0: ["08:00", "16:00"], 1: ["08:00", "16:00"], 2: ["08:00", "16:00"], 3: ["08:00", "16:00"], 4: ["08:00", "16:00"] };
const Hours = ({ pair }) => <span dir="ltr" className="inline-block">{pair[0]}–{pair[1]}</span>;

function WeekTable({ week, onChange, idPrefix, readOnly, caption }) {
  return (
    <table className="text-sm border-collapse [&_th]:border [&_td]:border [&_th]:border-slate-200 [&_td]:border-slate-200">
      <caption className="sr-only">{caption}</caption>
      <thead className="bg-slate-50 text-slate-600">
        <tr>
          <th scope="col" className="text-right px-3 py-1.5">יום</th>
          <th scope="col" className="text-right px-3 py-1.5">עובדים</th>
          <th scope="col" className="text-right px-3 py-1.5">משעה</th>
          <th scope="col" className="text-right px-3 py-1.5">עד שעה</th>
        </tr>
      </thead>
      <tbody>
        {DAY_NAMES.map((name, d) => {
          const pair = week[String(d)];
          const id = `${idPrefix}-${d}`;
          const set = next => onChange({ ...week, [String(d)]: next });
          const bad = pair && pair[0] >= pair[1];
          return (
            <tr key={d} className={pair ? "" : "text-slate-400"}>
              <th scope="row" className="text-right font-medium px-3 py-1.5">{name}</th>
              <td className="px-3 py-1.5 text-center">
                <input id={`${id}-on`} type="checkbox" checked={!!pair} disabled={readOnly} aria-label={`עובדים ביום ${name}`} className="accent-blue-600"
                  onChange={e => { const n = { ...week }; if (e.target.checked) n[String(d)] = ["08:00", "16:00"]; else delete n[String(d)]; onChange(n); }} />
              </td>
              {[0, 1].map(i => (
                <td key={i} className="px-3 py-1.5">
                  {pair && (readOnly ? <span dir="ltr">{pair[i]}</span> : (
                    <>
                      <label htmlFor={`${id}-${i}`} className="sr-only">{i ? "עד שעה" : "משעה"} ביום {name}</label>
                      <select id={`${id}-${i}`} value={pair[i]} aria-invalid={bad || undefined}
                        onChange={e => set(i ? [pair[0], e.target.value] : [e.target.value, pair[1]])}
                        className={`border rounded-md px-2 py-1 bg-white ${bad ? "border-red-500" : "border-slate-300"}`}>
                        {TIMES.map(t => <option key={t} value={t}>{t}</option>)}
                      </select>
                    </>
                  ))}
                </td>
              ))}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// "א'–ד' 08:00–16:00, ה' 08:00–13:00" — consecutive days with the same hours grouped; the hours
// read left to right inside the Hebrew text.
export function WeekSummary({ week }) {
  const short = ["א'", "ב'", "ג'", "ד'", "ה'", "ו'", "ש'"];
  const groups = [];
  for (let d = 0; d < 7; d++) {
    const pair = week?.[String(d)];
    const last = groups[groups.length - 1];
    if (pair && last && last.to === d - 1 && last.pair.join() === pair.join()) last.to = d;
    else if (pair) groups.push({ from: d, to: d, pair });
  }
  if (!groups.length) return <>אין ימי עבודה</>;
  return groups.map((g, i) => (
    <span key={g.from}>{i > 0 && ", "}{short[g.from]}{g.from === g.to ? "" : `–${short[g.to]}`} <Hours pair={g.pair} /></span>
  ));
}

// onDirty(bool): there are unsaved changes; guardRef: joins the page's leave question
// ({hasUnsaved, save, discard} — AdminPage's settingsGuardRef shape).
// alwaysOpen: shown as the editor right away (no "עריכה" button) — the round setup wants every
// detail in front of the user; "ביטול" goes back to the saved hours.
export default function WorkHoursPanel({ idPrefix = "wh", onSaved, onLoaded, note, onDirty, guardRef, alwaysOpen = false }) {
  const [data, setData] = useState(null); // {work_hours, days, users, can_edit}
  const [draft, setDraft] = useState(null); // null = reading
  const [adding, setAdding] = useState("");
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState({ type: "", text: "" });

  useEffect(() => {
    axios.get("/org-settings/work-hours")
      .then(r => { setData(r.data); onLoaded?.(r.data); })
      .catch(() => setMsg({ type: "error", text: "טעינת שעות העבודה נכשלה — נסו לרענן את הדף." }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const current = data ? { days: data.days, advisors: data.work_hours?.advisors || {} } : null;
  useEffect(() => {
    if (alwaysOpen && data?.can_edit && !draft) setDraft({ days: { ...(current.days || DEFAULT_DAYS) }, advisors: { ...current.advisors } });
  }, [alwaysOpen, data, draft]); // eslint-disable-line react-hooks/exhaustive-deps
  const dirty = !!draft && JSON.stringify(draft) !== JSON.stringify(current);
  useEffect(() => { onDirty?.(dirty); }, [dirty]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!guardRef) return undefined;
    guardRef.current = { hasUnsaved: () => dirty, save, discard: () => { setDraft(null); setMsg({ type: "", text: "" }); } };
    return () => { guardRef.current = null; };
  });
  useEffect(() => {
    if (!dirty) return undefined;
    const warn = e => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  if (!data) return msg.text ? <p role="alert" className="text-sm text-red-600">{msg.text}</p> : <p role="status" aria-label="טוען" className="text-sm text-slate-500">טוען את שעות העבודה...</p>;

  const view = draft || current;
  const nameOf = id => data.users.find(u => u.id === id)?.name || "משתמש";
  const invalid = [view.days, ...Object.values(view.advisors)].some(w => Object.values(w).some(p => p[0] >= p[1]));
  const noDays = !Object.keys(view.days).length;

  async function save() {
    if (!draft) return true;
    setSaving(true);
    setMsg({ type: "", text: "" });
    try {
      const r = await axios.put("/org-settings/work-hours", { work_hours: draft });
      const next = { ...data, ...r.data };
      setData(next);
      setDraft(null);
      setMsg({ type: "ok", text: "שעות העבודה נשמרו. מעכשיו כל הקישורים לקביעת פגישות יציעו רק את השעות האלה." });
      onSaved?.(next);
      return true;
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setMsg({ type: "error", text: typeof detail === "string" ? detail : "השמירה נכשלה — נסו שוב. מה שקבעתם עדיין כאן." });
      return false;
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      {note && <p className="text-sm text-slate-700">{note}</p>}
      {!draft && (
        <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-sm leading-relaxed">
          <b>כל הארגון:</b> <WeekSummary week={view.days} />
          {Object.keys(view.advisors).length > 0 && (
            <ul className="list-disc pr-5 mt-1">
              {Object.entries(view.advisors).map(([id, w]) => <li key={id}><b>{nameOf(id)}:</b> <WeekSummary week={w} /></li>)}
            </ul>
          )}
          {!data.work_hours && <p className="text-slate-600 mt-1">אלה שעות ברירת המחדל. עוד לא קבעתם שעות משלכם.</p>}
        </div>
      )}
      {draft && (
        <>
          <WeekTable week={draft.days} idPrefix={`${idPrefix}-org`} caption="שעות העבודה של הארגון"
            onChange={days => setDraft(d => ({ ...d, days }))} />
          <div className="flex flex-col gap-2">
            <h3 className="font-semibold text-slate-800">חריגות ליועצים</h3>
            <p className="text-sm text-slate-600">ליועץ שעובד בימים או בשעות אחרים. החריגה מחליפה עבורו את כל השבוע של הארגון.</p>
            {Object.entries(draft.advisors).map(([id, w]) => (
              <div key={id} className="border border-slate-200 rounded-xl p-3 flex flex-col gap-2">
                <div className="flex items-center justify-between gap-2">
                  <b>{nameOf(id)}</b>
                  <button type="button" onClick={() => setDraft(d => { const a = { ...d.advisors }; delete a[id]; return { ...d, advisors: a }; })}
                    aria-label={`ביטול החריגה של ${nameOf(id)}`} className="text-sm text-red-600 hover:underline">✕ ביטול החריגה</button>
                </div>
                <WeekTable week={w} idPrefix={`${idPrefix}-${id}`} caption={`שעות העבודה של ${nameOf(id)}`}
                  onChange={week => setDraft(d => ({ ...d, advisors: { ...d.advisors, [id]: week } }))} />
              </div>
            ))}
            <span className="flex flex-wrap items-center gap-2">
              <label htmlFor={`${idPrefix}-add`} className="text-sm text-slate-700">+ חריגה ליועץ</label>
              <select id={`${idPrefix}-add`} value={adding} onChange={e => setAdding(e.target.value)} className="border border-slate-300 rounded-md px-2 py-1 bg-white text-sm">
                <option value="">בחרו יועץ...</option>
                {data.users.filter(u => !draft.advisors[u.id]).map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
              </select>
              <button type="button" disabled={!adding} onClick={() => { setDraft(d => ({ ...d, advisors: { ...d.advisors, [adding]: { ...d.days } } })); setAdding(""); }}
                className="text-sm px-3 py-1 rounded-lg border border-blue-600 text-blue-700 bg-white disabled:opacity-40">הוספה</button>
            </span>
          </div>
          {invalid && <p role="alert" className="text-sm text-red-600">בשורה המסומנת באדום שעת הסיום לא אחרי שעת ההתחלה.</p>}
          {noDays && <p role="alert" className="text-sm text-red-600">יש לבחור לפחות יום עבודה אחד לארגון.</p>}
        </>
      )}
      {data.can_edit ? (
        <div className="flex flex-wrap items-center gap-3">
          {draft ? (
            <>
              <button type="button" onClick={save} disabled={saving || !dirty || invalid || noDays} className="btn-blue px-5 py-2 text-sm disabled:opacity-50">{saving ? "שומר..." : "שמור שינויים"}</button>
              <button type="button" onClick={() => { setDraft(null); setMsg({ type: "", text: "" }); }} disabled={saving} className="btn-ghost px-4 py-2 text-sm">ביטול</button>
              {dirty && !msg.text && <span role="status" className="text-sm text-amber-800">⚠ יש שינויים שלא נשמרו</span>}
            </>
          ) : (
            <button type="button" onClick={() => { setDraft({ days: { ...(current.days || DEFAULT_DAYS) }, advisors: { ...current.advisors } }); setMsg({ type: "", text: "" }); }}
              className="btn-blue px-5 py-2 text-sm">עריכה</button>
          )}
          {msg.text && <span role={msg.type === "error" ? "alert" : "status"} className={`text-sm ${msg.type === "error" ? "text-red-600" : "text-green-700"}`}>{msg.text}</span>}
        </div>
      ) : (
        <p className="text-sm text-slate-600">רק מי שיש לו הרשאה לערוך את הגדרות הארגון יכול לשנות את השעות.</p>
      )}
    </div>
  );
}
