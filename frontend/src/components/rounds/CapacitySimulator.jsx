import { useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { capacityLines } from "./CapacityStep";
import { MONTH_NAMES, PLAN_PART_LABELS } from "./roundsShared";

// "מה אם" (stage 3ב-3א) — tries changes to an advisor's month in "שעות ליועצים" and shows the
// check before / after (POST /rounds/{id}/capacity/simulate — backend/round_capacity_sim.py).
// Nothing is saved until "להחיל" (POST .../capacity/apply: confirm=false lists what will happen,
// confirm=true does it — the round only, never the card); the list of changes is kept in this
// browser meanwhile, so closing by mistake doesn't lose it.

const hoursOf = m => {
  const h = Math.round((Math.abs(m) / 60) * 10) / 10;
  return h === 1 ? "שעה אחת" : `${h} שעות`;
};
const KIND_LABEL = { remote: "פגישות מרחוק", physical: "פגישות פיזיות" };
const LENGTHS = Array.from({ length: 16 }, (_, i) => (i + 1) * 15);
const HOURS = Array.from({ length: 27 }, (_, i) => `${String(7 + Math.floor(i / 2)).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);
const REJECT_TEXT = {
  school: "בית הספר לא בסבב", advisor: "היועץ לא נמצא", minutes: "אורך לא תקין", month: "חודש לא מתאים",
  count: "מספר פגישות לא מתאים", day: "תאריך מחוץ לחודש", hours: "שעות לא תקינות", event: "אירוע לא תקין", kind: "שינוי לא מוכר",
  nothing: "אין מה לבטל",
};
const CHANGE_TYPES = [
  ["move_advisor", "להעביר בית ספר ליועץ אחר"],
  ["length", "לשנות אורך פגישה"],
  ["move_month", "להעביר פגישות לחודש אחר"],
  ["to_remote", "פגישה פיזית → מרחוק"],
  ["add_field_day", "להוסיף יום שטח"],
  ["ignore_event", "מה אם אירוע ביומן יתבטל"],
];

function statusText(l) {
  if (!l) return "אין פגישות";
  if (l.status === "ok") return "✓ יש מספיק זמן";
  if (l.status === "risk") return "כמעט מלא";
  if (l.status === "short") return l.supply == null ? "חסר זמן" : `חסרות ${hoursOf(l.demand - l.supply)}`;
  return "לא ידוע (היומן לא נקרא)";
}
// "4 מתוך 7 שעות" — what is asked of the free time, so a change shows even when the status stays.
const usage = l => (l && l.supply != null ? ` (${hoursOf(l.demand)} מבוקשות מתוך ${hoursOf(l.supply)} פנויות)` : "");
const statusClass = s => ({ ok: "text-emerald-800", risk: "text-amber-800", short: "text-red-700" }[s] || "text-slate-700");
const dayText = iso => (iso ? `${iso.slice(8, 10)}/${iso.slice(5, 7)}` : "");
const span = (a, b) => `⁦${a}–${b}⁩`;
const draftKey = (roundId, advisorId, month) => `capsim:${roundId}:${advisorId}:${month}`;

function readDraft(key) {
  try {
    return JSON.parse(localStorage.getItem(key) || "[]");
  } catch {
    return [];
  }
}

export default function CapacitySimulator({ roundId, advisorId, advisorName, month, onClose, onApplied }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const key = draftKey(roundId, advisorId, month);
  const [changes, setChanges] = useState(() => readDraft(key));
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(null); // the change type whose form is open
  const [preview, setPreview] = useState(null); // "להחיל": what will happen, before confirming
  const [grant, setGrant] = useState({}); // {school_id: true} — give the new advisor access
  const [applying, setApplying] = useState(false);
  const [rerun, setRerun] = useState(0);
  const seq = useRef(0);

  useEffect(() => {
    try {
      if (changes.length) localStorage.setItem(key, JSON.stringify(changes));
      else localStorage.removeItem(key);
    } catch { /* private window: the list just isn't kept */ }
    const mine = ++seq.current;
    setBusy(true);
    const t = setTimeout(() => {
      axios.post(`/rounds/${roundId}/capacity/simulate`, { advisor_id: advisorId, month, changes })
        .then(r => { if (mine === seq.current) { setData(r.data); setError(""); } })
        .catch(() => { if (mine === seq.current) setError("החישוב נכשל. נסו שוב בעוד רגע."); })
        .finally(() => { if (mine === seq.current) setBusy(false); });
    }, 350);
    return () => clearTimeout(t);
  }, [changes, roundId, advisorId, month, key, rerun]);

  const body = { advisor_id: advisorId, month, changes };
  async function askApply() {
    setApplying(true);
    setError("");
    try {
      const r = await axios.post(`/rounds/${roundId}/capacity/apply`, body);
      setPreview(r.data);
      setGrant(Object.fromEntries((r.data.preview.needs_access || []).map(n => [n.school_id, true])));
    } catch (e) {
      setError(e.response?.data?.detail?.message || "הבדיקה לפני ההחלה נכשלה. נסו שוב.");
    } finally {
      setApplying(false);
    }
  }
  async function confirmApply() {
    setApplying(true);
    setError("");
    try {
      const r = await axios.post(`/rounds/${roundId}/capacity/apply`, {
        ...body, confirm: true, seen: preview.seen, seen_drops: (preview.preview.drops || []).map(d => d.id),
        grant_access: Object.keys(grant).filter(sid => grant[sid]),
      });
      try { localStorage.removeItem(key); } catch { /* fine */ }
      onApplied?.(r.data);
      onClose();
    } catch (e) {
      const d = e.response?.data?.detail;
      if (d?.code === "simulation_changed") {
        setPreview(null);
        setRerun(n => n + 1);
      }
      setError(d?.message || "ההחלה נכשלה. נסו שוב.");
    } finally {
      setApplying(false);
    }
  }

  const names = useMemo(() => Object.fromEntries((data?.options.advisors || []).map(a => [a.id, a.name])), [data]);
  const before = useMemo(() => capacityLines(data?.before), [data]);
  const after = useMemo(() => capacityLines(data?.after), [data]);
  const find = (ls, aid, m, kind) => ls.find(l => l.aid === aid && l.month === m && l.kind === kind);
  const mine = ["remote", "physical"].filter(k => find(before, advisorId, month, k) || find(after, advisorId, month, k));
  // Other lines a change touched (another advisor, another month).
  const others = [];
  for (const l of [...before, ...after]) {
    if ((l.aid === advisorId && l.month === month) || others.some(o => o.aid === l.aid && o.month === l.month && o.kind === l.kind)) continue;
    const b = find(before, l.aid, l.month, l.kind);
    const a = find(after, l.aid, l.month, l.kind);
    if (!b || !a || b.status !== a.status || b.demand !== a.demand || b.supply !== a.supply) others.push({ aid: l.aid, month: l.month, kind: l.kind, b, a });
  }
  const monthWindow = (data?.before.months || []).find(m => m.month === month);
  const contributions = data?.options.contributions || [];
  const schoolsOfLine = [];
  for (const c of contributions) {
    const ex = schoolsOfLine.find(s => s.school_id === c.school_id && s.part === c.part);
    if (ex) { ex.count += c.count; ex.physical = ex.physical || c.kind === "physical"; } else schoolsOfLine.push({ ...c, physical: c.kind === "physical" });
  }
  const schoolLabel = s => `${s.school} · ${PLAN_PART_LABELS[s.part] || s.part} · ${s.count === 1 ? "פגישה אחת" : `${s.count} פגישות`} · ${hoursOf(s.count * s.length)}`;

  function describe(c) {
    const s = schoolsOfLine.find(x => x.school_id === c.school_id && x.part === c.part);
    const school = s ? `${s.school} (${PLAN_PART_LABELS[s.part] || s.part})` : "בית ספר";
    switch (c.kind) {
      case "move_advisor": return `${school} עובר ל${names[c.to_advisor_id] || "יועץ אחר"}`;
      case "length": return c.school_id ? `${school}: פגישה של ${c.minutes} דקות` : `כל הפגישות של ${advisorName} בחודש: ${c.minutes} דקות`;
      case "move_month": return `${school}: ${c.count === 1 ? "פגישה אחת עוברת" : `${c.count} פגישות עוברות`} מ${MONTH_NAMES[c.from]} ל${MONTH_NAMES[c.to]}`;
      case "to_remote": return `${school}: הפגישה ב${MONTH_NAMES[c.month]} מרחוק ולא פיזית`;
      case "add_field_day": return `יום שטח ב־${dayText(c.day)}${c.from ? ` (${span(c.from, c.to)})` : ""}`;
      case "ignore_event": return `האירוע ב־${dayText(c.day)} ${span(c.from, c.to)} מתבטל`;
      default: return c.kind;
    }
  }
  const add = c => { setChanges(prev => [...prev, c]); setAdding(null); setPreview(null); };
  const remove = i => { setChanges(prev => prev.filter((_, j) => j !== i)); setPreview(null); };
  const applicable = changes.some(c => c.kind !== "ignore_event");

  return (
    <div className="fixed inset-0 z-[80] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="cap-sim-title" onKeyDown={handleKeyDown} dir="rtl"
        className="bg-white rounded-xl shadow-xl w-full max-w-3xl max-h-[90vh] overflow-y-auto p-5 flex flex-col gap-4">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="cap-sim-title" className="font-bold text-slate-900 text-lg">מה אם — {advisorName} · {MONTH_NAMES[month] || month}</h2>
            <p className="text-sm text-slate-600">מנסים שינויים ורואים מיד אם הבעיה נפתרת. שום דבר לא נשמר עד שלוחצים "להחיל".</p>
          </div>
          <button type="button" aria-label="סגירה" onClick={onClose} className="text-slate-500 hover:text-slate-800 text-xl leading-none">✕</button>
        </div>

        <section aria-labelledby="cap-sim-result" className="rounded-lg border border-slate-200 p-3 flex flex-col gap-1.5">
          <h3 id="cap-sim-result" className="font-bold text-slate-800 text-sm">התוצאה</h3>
          {busy && <p role="status" aria-label="מחשב" className="text-sm text-slate-500">מחשב...</p>}
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          {data && mine.map(k => {
            const b = find(before, advisorId, month, k);
            const a = find(after, advisorId, month, k);
            return (
              <p key={k} className="text-sm">
                <b>{KIND_LABEL[k]}:</b> לפני: <span className={statusClass(b?.status)}>{statusText(b)}{usage(b)}</span>
                {" ← "}אחרי: <span className={`font-bold ${statusClass(a?.status)}`}>{statusText(a)}{usage(a)}</span>
              </p>
            );
          })}
          {others.length > 0 && (
            <>
              <p className="text-sm text-slate-700 mt-1">שינויים אצל אחרים:</p>
              <ul className="text-sm list-disc pr-5">
                {others.map(o => (
                  <li key={`${o.aid}|${o.month}|${o.kind}`}>
                    {names[o.aid] || "יועץ"} · {MONTH_NAMES[o.month]} · {KIND_LABEL[o.kind]}: היה <span className={statusClass(o.b?.status)}>{statusText(o.b)}{usage(o.b)}</span>
                    {" ← "}<span className={`font-bold ${statusClass(o.a?.status)}`}>{statusText(o.a)}{usage(o.a)}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
          {(data?.warnings || []).map((w, i) => (
            <p key={i} className="text-sm text-amber-900 bg-amber-50 rounded px-2 py-1">
              ל{names[w.advisor_id] || "יועץ"} אין גישה ל{schoolsOfLine.find(s => s.school_id === w.school_id)?.school || "בית הספר"}. כשתחילו את השינוי, תתבקשו לתת לו גישה.
            </p>
          ))}
          {(data?.rejected || []).map(r => (
            <p key={r.index} role="alert" className="text-sm text-red-700">השינוי "{describe(changes[r.index] || {})}" לא נלקח בחשבון: {REJECT_TEXT[r.reason] || r.reason}.</p>
          ))}
        </section>

        <section aria-labelledby="cap-sim-changes" className="flex flex-col gap-2">
          <h3 id="cap-sim-changes" className="font-bold text-slate-800 text-sm">השינויים שניסיתם</h3>
          {changes.length === 0 && <p className="text-sm text-slate-600">עוד לא נוסה שינוי. בחרו שינוי למטה.</p>}
          <ul className="flex flex-col gap-1">
            {changes.map((c, i) => (
              <li key={i} className="flex items-center justify-between gap-2 text-sm bg-slate-50 rounded px-2 py-1">
                <span>{describe(c)}</span>
                <button type="button" aria-label={`הסרת השינוי: ${describe(c)}`} onClick={() => remove(i)} className="text-slate-500 hover:text-red-700">✕</button>
              </li>
            ))}
          </ul>
        </section>

        <section aria-labelledby="cap-sim-try" className="flex flex-col gap-2">
          <h3 id="cap-sim-try" className="font-bold text-slate-800 text-sm">לנסות שינוי</h3>
          <div className="flex flex-wrap gap-2">
            {CHANGE_TYPES.map(([kind, label]) => (
              <button key={kind} type="button" aria-pressed={adding === kind} onClick={() => setAdding(adding === kind ? null : kind)}
                className={`text-sm px-3 py-1.5 rounded-lg border ${adding === kind ? "bg-blue-600 text-white border-blue-600" : "bg-white border-slate-300 text-slate-800 hover:bg-slate-50"}`}>
                {label}
              </button>
            ))}
          </div>
          {adding && data && (
            <ChangeForm key={adding} kind={adding} options={data.options} schools={schoolsOfLine} schoolLabel={schoolLabel} advisorId={advisorId}
              advisorName={advisorName} month={month} monthWindow={monthWindow} onAdd={add} onCancel={() => setAdding(null)} />
          )}
        </section>

        {preview && (
          <section aria-labelledby="cap-sim-confirm" className="rounded-lg border-2 border-blue-600 p-3 flex flex-col gap-2 text-sm">
            <h3 id="cap-sim-confirm" className="font-bold text-slate-900">להחיל את השינויים? זה מה שיקרה:</h3>
            <ul className="list-disc pr-5 flex flex-col gap-0.5">
              {changes.filter(c => c.kind !== "ignore_event").map((c, i) => <li key={i}>{describe(c)} — בסבב הזה בלבד, הכרטיס של בית הספר לא משתנה.</li>)}
              {preview.preview.link_updates > 0 && (
                <li>{preview.preview.link_updates === 1 ? "בקשה אחת שכבר נשלחה" : `${preview.preview.link_updates} בקשות שכבר נשלחו`} תתעדכן באותו קישור (יועץ או אורך). פגישות שכבר נקבעו לא משתנות.</li>
              )}
              {preview.preview.field_days.length > 0 && <li>יתווסף ל{advisorName} יום שטח: {preview.preview.field_days.map(dayText).join(", ")}.</li>}
              {(preview.preview.hours_not_kept || []).length > 0 && (
                <li>השעות שבחרתם ליום השטח ({preview.preview.hours_not_kept.map(dayText).join(", ")}) לא נשמרות, כי לפגישות של החודש לא נבחרו ימים מסוימים — ביום הזה אפשר יהיה לקבוע בכל שעות העבודה.</li>
              )}
            </ul>
            {preview.preview.drops.length > 0 && (
              <p className="text-amber-900 bg-amber-50 rounded px-2 py-1">
                הקישור שנשלח יוסר מ: {preview.preview.drops.map(d => d.school_name).filter(Boolean).join(", ")} — כי החודש או פיזי/מרחוק השתנו. אחרי ההחלה הם יופיעו כ"חסרה פגישה ולא נשלחה בקשה", ותוכלו לשלוח להם תזכורת.
              </p>
            )}
            {(preview.preview.needs_access || []).map(n => (
              <label key={n.school_id} className="flex items-center gap-2">
                <input type="checkbox" className="accent-blue-600" checked={!!grant[n.school_id]}
                  onChange={e => setGrant(g => ({ ...g, [n.school_id]: e.target.checked }))} />
                לתת ל{names[n.advisor_id] || "יועץ"} גישה ל{schoolsOfLine.find(s => s.school_id === n.school_id)?.school || "בית הספר"} (בלי זה ההעברה לא תתבצע)
              </label>
            ))}
            {preview.preview.not_applied.length > 0 && (
              <p className="text-slate-700">אירוע ביומן לא משתנה מכאן — יש לבקש מ{advisorName} לבטל או להזיז אותו ביומן.</p>
            )}
            <span className="flex gap-2">
              <button type="button" disabled={applying || (preview.preview.needs_access || []).some(n => !grant[n.school_id])}
                onClick={confirmApply} className="text-sm px-3 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-50">
                {applying ? "מחיל..." : "כן, להחיל"}
              </button>
              <button type="button" onClick={() => setPreview(null)} className="text-sm px-3 py-1.5 rounded-lg border border-slate-300 bg-white">ביטול</button>
            </span>
          </section>
        )}

        <div className="flex items-center justify-between gap-2 border-t border-slate-200 pt-3">
          <p className="text-xs text-slate-600">עד שלוחצים "להחיל", שום דבר לא נשמר. ההחלה משנה את הסבב הזה בלבד, לא את כרטיס בית הספר.</p>
          <span className="flex gap-2">
            {changes.length > 0 && <button type="button" onClick={() => { setChanges([]); setPreview(null); }} className="text-sm px-3 py-1.5 rounded-lg border border-slate-300 bg-white">לנקות הכל</button>}
            {applicable && !preview && (
              <button type="button" disabled={busy || applying || (data?.rejected || []).length > 0} onClick={askApply}
                className="text-sm px-3 py-1.5 rounded-lg border border-blue-600 text-blue-700 bg-white disabled:opacity-50">
                להחיל את השינויים
              </button>
            )}
            <button type="button" onClick={onClose} className="text-sm px-3 py-1.5 rounded-lg bg-blue-600 text-white">סגירה</button>
          </span>
        </div>
      </div>
    </div>
  );
}

function Field({ id, label, children }) {
  return (
    <label htmlFor={id} className="flex flex-col gap-1 text-sm text-slate-800">
      {label}
      {children}
    </label>
  );
}
const SELECT = "border border-slate-300 rounded-lg px-2 py-1.5 bg-white text-sm";

function ChangeForm({ kind, options, schools, schoolLabel, advisorId, advisorName, month, monthWindow, onAdd, onCancel }) {
  const physical = schools.filter(s => s.physical);
  const pool = kind === "to_remote" ? physical : schools;
  const [schoolKey, setSchoolKey] = useState(pool[0] ? `${pool[0].school_id}|${pool[0].part}` : "");
  const [toAdvisor, setToAdvisor] = useState("");
  const [minutes, setMinutes] = useState(45);
  const [scope, setScope] = useState("all");
  const [toMonth, setToMonth] = useState((options.months || []).find(m => m !== month) || "");
  const [count, setCount] = useState(1);
  const [day, setDay] = useState(monthWindow?.start || "");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [event, setEvent] = useState(0);
  const [sid, part] = schoolKey.split("|");
  const school = schools.find(s => s.school_id === sid && s.part === part);
  const access = options.access?.[sid];
  const events = options.events || [];
  const needsSchool = ["move_advisor", "move_month", "to_remote"].includes(kind) || (kind === "length" && scope === "school");

  let change = null;
  if (kind === "move_advisor" && school && toAdvisor) change = { kind, school_id: sid, part, to_advisor_id: toAdvisor };
  if (kind === "length") change = scope === "school" ? (school ? { kind, school_id: sid, part, minutes } : null) : { kind, minutes };
  if (kind === "move_month" && school && toMonth) change = { kind, school_id: sid, part, from: month, to: toMonth, count };
  if (kind === "to_remote" && school) change = { kind, school_id: sid, part, month };
  if (kind === "add_field_day" && day) change = { kind, day, ...(from && to ? { from, to } : {}) };
  if (kind === "ignore_event" && events[event]) change = { kind, day: events[event].day, from: events[event].from, to: events[event].to };

  if (needsSchool && !pool.length) {
    return <p className="text-sm text-slate-700">{kind === "to_remote" ? "אין בחודש הזה פגישות פיזיות." : "אין בשורה הזו פגישות של בתי ספר."}</p>;
  }
  if (kind === "ignore_event" && !events.length) return <p className="text-sm text-slate-700">אין אירועים ביומן בחודש הזה, או שהיומן לא נקרא.</p>;
  return (
    <div className="rounded-lg border border-blue-200 bg-blue-50/40 p-3 flex flex-col gap-2">
      {kind === "length" && (
        <Field id="sim-scope" label="על אילו פגישות?">
          <select id="sim-scope" className={SELECT} value={scope} onChange={e => setScope(e.target.value)}>
            <option value="all">כל הפגישות של {advisorName} בחודש</option>
            <option value="school">בית ספר אחד</option>
          </select>
        </Field>
      )}
      {needsSchool && (
        <Field id="sim-school" label="בית ספר">
          <select id="sim-school" className={SELECT} value={schoolKey} onChange={e => setSchoolKey(e.target.value)}>
            {pool.map(s => <option key={`${s.school_id}|${s.part}`} value={`${s.school_id}|${s.part}`}>{schoolLabel(s)}</option>)}
          </select>
        </Field>
      )}
      {kind === "move_advisor" && (
        <Field id="sim-advisor" label="לאיזה יועץ?">
          <select id="sim-advisor" className={SELECT} value={toAdvisor} onChange={e => setToAdvisor(e.target.value)}>
            <option value="">בחרו יועץ</option>
            {options.advisors.filter(a => a.id !== advisorId).map(a => (
              <option key={a.id} value={a.id}>{a.name}{access && !access.includes(a.id) ? " (אין גישה לבית הספר)" : ""}</option>
            ))}
          </select>
        </Field>
      )}
      {kind === "length" && (
        <Field id="sim-minutes" label="אורך פגישה">
          <select id="sim-minutes" className={SELECT} value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
            {LENGTHS.map(m => <option key={m} value={m}>{m} דקות</option>)}
          </select>
        </Field>
      )}
      {kind === "move_month" && (
        <div className="flex flex-wrap gap-3">
          <Field id="sim-to-month" label="לאיזה חודש?">
            <select id="sim-to-month" className={SELECT} value={toMonth} onChange={e => setToMonth(e.target.value)}>
              {(options.months || []).filter(m => m !== month).map(m => <option key={m} value={m}>{MONTH_NAMES[m] || m}</option>)}
            </select>
          </Field>
          <Field id="sim-count" label="כמה פגישות?">
            <select id="sim-count" className={SELECT} value={count} onChange={e => setCount(Number(e.target.value))}>
              {Array.from({ length: Math.max(1, school?.count || 1) }, (_, i) => i + 1).map(n => <option key={n} value={n}>{n}</option>)}
            </select>
          </Field>
        </div>
      )}
      {kind === "add_field_day" && (
        <div className="flex flex-wrap gap-3">
          <Field id="sim-day" label="תאריך">
            <input id="sim-day" type="date" className={SELECT} value={day} min={monthWindow?.start} max={monthWindow?.end} onChange={e => setDay(e.target.value)} />
          </Field>
          <Field id="sim-from" label="משעה (לא חובה)">
            <select id="sim-from" className={SELECT} value={from} onChange={e => setFrom(e.target.value)}>
              <option value="">כל היום</option>
              {HOURS.map(h => <option key={h} value={h}>{h}</option>)}
            </select>
          </Field>
          <Field id="sim-to" label="עד שעה">
            <select id="sim-to" className={SELECT} value={to} onChange={e => setTo(e.target.value)} disabled={!from}>
              <option value="">—</option>
              {HOURS.filter(h => !from || h > from).map(h => <option key={h} value={h}>{h}</option>)}
            </select>
          </Field>
        </div>
      )}
      {kind === "ignore_event" && (
        <Field id="sim-event" label="איזה אירוע?">
          <select id="sim-event" className={SELECT} value={event} onChange={e => setEvent(Number(e.target.value))}>
            {events.map((e, i) => (
              <option key={i} value={i}>
                {dayText(e.day)} {span(e.from, e.to)} · {e.ours ? (e.title ? `פגישה עם ${e.title}` : "פגישה במערכת") : e.private ? "אירוע פרטי" : (e.title || "ללא כותרת")}
              </option>
            ))}
          </select>
        </Field>
      )}
      <span className="flex gap-2">
        <button type="button" disabled={!change} onClick={() => onAdd(change)} className="text-sm px-3 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-50">לנסות</button>
        <button type="button" onClick={onCancel} className="text-sm px-3 py-1.5 rounded-lg border border-slate-300 bg-white">ביטול</button>
      </span>
    </div>
  );
}
