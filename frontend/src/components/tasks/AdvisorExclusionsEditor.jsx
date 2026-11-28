import { useEffect, useMemo, useState } from "react";
import axios from "axios";

// "יועצים שקובעים לעצמם": advisors who book some (or all) of their meetings themselves, so a
// meeting task / round never requests those parts — the school is asked only for what's left
// (task_logic.apply_advisor_exclusions). value = {advisor_id: ["all"] | ["gefen", ...]}.
// undefined = not set yet: filled from the org's default list (GET /tasks/advisor-exclusions-default)
// once it loads. A list that differs from the default can be saved as the new default.
// impact(id, types) (optional) = a short text of what marking this advisor means here;
// firstIds (optional) = advisors shown first in the list, under firstLabel.
export const EXCLUSION_TYPES = [
  { value: "gefen", label: "גפן" },
  { value: "current", label: "שוטף" },
  { value: "district", label: "מחוז" },
  { value: "takuma", label: "תקומה" },
];

export function exclusionTypesLabel(types) {
  if (!types?.length || types.includes("all")) return "כל הסוגים";
  return EXCLUSION_TYPES.filter(t => types.includes(t.value)).map(t => t.label).join(", ");
}

function sameMap(a, b) {
  const ka = Object.keys(a || {}), kb = Object.keys(b || {});
  return ka.length === kb.length && ka.every(k => JSON.stringify(a[k]) === JSON.stringify((b || {})[k]));
}

const typeBtn = active => `text-sm px-2.5 py-1 rounded-lg border ${active ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-slate-400 text-slate-800 bg-white hover:bg-slate-50"}`;

export default function AdvisorExclusionsEditor({ value, onChange, users = [], idPrefix = "exclusions", impact = null, firstIds = null, firstLabel = "" }) {
  const [orgDefault, setOrgDefault] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [savingDefault, setSavingDefault] = useState(false);
  const [defaultMsg, setDefaultMsg] = useState("");

  useEffect(() => {
    axios.get("/tasks/advisor-exclusions-default")
      .then(r => {
        const d = r.data?.advisor_exclusions || {};
        setOrgDefault(d);
        if (value === undefined) onChange(d);
      })
      .catch(() => { setLoadFailed(true); if (value === undefined) onChange({}); });
  }, []);

  const list = value || {};
  const nameOf = id => { const u = users.find(x => x.id === id); return u ? (u.full_name || u.email) : "יועץ"; };
  const sorted = useMemo(() => {
    const first = firstIds || new Set();
    return [...users].sort((a, b) => Number(first.has(b.id)) - Number(first.has(a.id))
      || (a.full_name || a.email || "").localeCompare(b.full_name || b.email || "", "he"));
  }, [users, firstIds]);
  const q = query.trim().toLowerCase();
  const shown = sorted.filter(u => !q || `${u.full_name || ""} ${u.email || ""}`.toLowerCase().includes(q));
  const differs = orgDefault !== null && !sameMap(list, orgDefault);

  function toggle(id) {
    const next = { ...list };
    if (next[id]) delete next[id]; else next[id] = ["all"];
    onChange(next);
  }
  // "כל הסוגים" or some of them; taking off the last one goes back to all.
  function toggleType(id, type) {
    const current = list[id].includes("all") ? [] : list[id];
    const picked = EXCLUSION_TYPES.map(t => t.value).filter(v => (v === type) !== current.includes(v));
    onChange({ ...list, [id]: picked.length ? picked : ["all"] });
  }

  async function saveDefault() {
    setSavingDefault(true);
    setDefaultMsg("");
    try {
      const r = await axios.put("/tasks/advisor-exclusions-default", { advisor_exclusions: list });
      setOrgDefault(r.data?.advisor_exclusions || {});
      setDefaultMsg("נשמר כברירת המחדל של הארגון.");
    } catch {
      setDefaultMsg("השמירה נכשלה — נסו שוב.");
    } finally {
      setSavingDefault(false);
    }
  }

  return (
    <section aria-labelledby={`${idPrefix}-title`} className="border border-slate-200 bg-white rounded-xl p-4 flex flex-col gap-3 text-sm">
      <h3 id={`${idPrefix}-title`} className="text-base font-bold text-slate-800">יש יועצים שקובעים את הפגישות שלהם בעצמם?</h3>
      <div className="text-slate-700">
        <p>סמנו אותם כאן. בתי הספר לא יקבלו בקשה לקבוע איתם פגישה.</p>
        <p className="mt-1"><i>לדוגמה:</i> לאלון יש יועץ גפן (יוסי) ויועצת שוטף (דנה). אם תסמנו את יוסי, אלון יתבקש לקבוע רק פגישת שוטף עם דנה.</p>
      </div>
      {loadFailed && <p role="alert" className="text-amber-700">טעינת רשימת ברירת המחדל של הארגון נכשלה — הרשימה התחילה ריקה.</p>}

      <div>
        <button type="button" aria-expanded={open} aria-controls={`${idPrefix}-list`} onClick={() => { setOpen(o => !o); setQuery(""); }}
          className="w-full flex items-center justify-between gap-2 border border-slate-400 rounded-lg px-3 py-2 text-right hover:bg-slate-50">
          <span>{Object.keys(list).length ? `נבחרו ${Object.keys(list).length} יועצים` : "בחירת יועצים"}</span>
          <span aria-hidden="true">{open ? "▴" : "▾"}</span>
        </button>
        {open && (
          <div id={`${idPrefix}-list`} className="border border-slate-300 rounded-lg mt-1 p-2 flex flex-col gap-2"
            onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } }}>
            <label htmlFor={`${idPrefix}-search`} className="sr-only">חיפוש יועץ</label>
            <input id={`${idPrefix}-search`} autoFocus value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש לפי שם"
              className="text-sm border border-slate-300 rounded-lg px-3 py-1.5" />
            <ul className="max-h-64 overflow-y-auto">
              {shown.map((u, i) => {
                const isFirst = firstIds?.has(u.id);
                const heading = firstIds && (i === 0 || firstIds.has(shown[i - 1].id) !== isFirst) ? (isFirst ? firstLabel : "שאר הארגון") : null;
                return (
                  <li key={u.id}>
                    {heading && <span className="block px-2 pt-2 pb-1 text-sm font-semibold text-slate-600">{heading}</span>}
                    <label className="flex items-center gap-2 px-2 py-1.5 rounded-lg cursor-pointer hover:bg-slate-50">
                      <input type="checkbox" checked={!!list[u.id]} onChange={() => toggle(u.id)} className="accent-blue-600" />
                      {u.full_name || u.email}
                    </label>
                  </li>
                );
              })}
              {!shown.length && <li className="px-2 py-2 text-slate-500">אין יועץ בשם הזה.</li>}
            </ul>
            <button type="button" onClick={() => setOpen(false)} className="self-start text-sm px-4 py-1.5 rounded-lg border border-slate-400 hover:bg-slate-50">סיום</button>
          </div>
        )}
      </div>

      {Object.keys(list).length === 0 ? <p className="text-slate-600">לא נבחרו יועצים. כל בתי הספר יתבקשו לקבוע את הפגישות שלהם.</p> : (
        <ul className="flex flex-col divide-y divide-slate-100 border border-slate-200 rounded-lg">
          {Object.entries(list).sort(([a], [b]) => nameOf(a).localeCompare(nameOf(b), "he")).map(([id, types]) => {
            const all = types.includes("all");
            return (
              <li key={id} className="px-3 py-2 flex flex-col gap-1.5">
                <span className="flex items-center justify-between gap-2">
                  <b className="text-slate-800">{nameOf(id)}</b>
                  <button type="button" onClick={() => toggle(id)} aria-label={`הסרת ${nameOf(id)} מהרשימה`} className="text-slate-600 hover:text-red-600 hover:underline">הסרה</button>
                </span>
                <span role="group" aria-label={`אילו פגישות ${nameOf(id)} קובע/ת לעצמו`} className="flex flex-wrap items-center gap-1.5">
                  <span className="text-slate-600">קובע/ת לעצמו:</span>
                  <button type="button" aria-pressed={all} onClick={() => onChange({ ...list, [id]: ["all"] })} className={typeBtn(all)}>כל הפגישות</button>
                  {EXCLUSION_TYPES.map(t => (
                    <button key={t.value} type="button" aria-pressed={!all && types.includes(t.value)} onClick={() => toggleType(id, t.value)}
                      className={typeBtn(!all && types.includes(t.value))}>{t.label}</button>
                  ))}
                </span>
                {impact && <span className="text-slate-600">{impact(id, types)}</span>}
              </li>
            );
          })}
        </ul>
      )}
      {differs && (
        <div className="flex items-center gap-3 flex-wrap">
          <span className="text-slate-600">הרשימה שונה מברירת המחדל של הארגון.</span>
          <button type="button" disabled={savingDefault} onClick={saveDefault} className="text-blue-700 hover:underline">לשמור גם כברירת מחדל לארגון</button>
          <button type="button" onClick={() => onChange(orgDefault)} className="text-slate-700 hover:underline">לחזור לברירת המחדל</button>
        </div>
      )}
      {defaultMsg && <p role="status" className="text-slate-600">{defaultMsg}</p>}
    </section>
  );
}
