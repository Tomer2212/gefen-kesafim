import { useMemo, useState } from "react";
import * as XLSX from "xlsx";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { MEETING_SERVICE_TYPE_LABELS, formatDateDMY } from "../tasks/taskShared";
import { PLAN_PART_LABELS } from "./roundsShared";

// "בעיות" — what the round's tasks asked that its settings (as they are, or as they're about to be
// saved) no longer include; the manager decides on each one (backend/round_conflicts.py).

// The conflicts of a refused save (409 round_task_conflicts), or null.
export function roundConflictsOf(err) {
  const detail = err?.response?.data?.detail;
  return err?.response?.status === 409 && detail?.code === "round_task_conflicts" ? detail.conflicts : null;
}

const KINDS = [
  { kind: "school", title: "בתי ספר שהוצאו מהסבב ועדיין נמצאים במשימה" },
  { kind: "parts", title: "פגישות שהמשימה ביקשה והסבב כבר לא כולל" },
  { kind: "dates", title: "תאריכים שמחוץ לסבב" },
  { kind: "scheduled", title: "משימות מתוזמנות שחורגות מהסבב" },
  { kind: "closed", title: "משימות פעילות בסבב שנסגר" },
];

export const EXCEPTION_KIND_LABELS = {
  school: "בית ספר שאינו בסבב", parts: "פגישה שאינה בסבב", dates: "תאריכים מחוץ לסבב",
  closed: "המשימה ממשיכה אף שהסבב נסגר", scheduled: "משימה מתוזמנת החורגת מהסבב",
};

const ALIGN_EFFECT = {
  school: "לא יקבל תזכורות, לא ייספר במשימה, והקישור ששלחנו ייחסם",
  parts: "הפגישה לא תיספר כחסרה, לא תישלח עליה תזכורת, והקישור יפסיק להציע אותה",
  dates: "הקישור יציע רק תאריכים שבתוך הסבב",
  scheduled: "התאריכים והיועצים הקובעים לעצמם יותאמו לסבב; אם סוג הפגישה אינו בסבב — המשימה לא תישלח",
  closed: "לא יישלחו תזכורות והקישורים ייחסמו, עד שהסבב ייפתח מחדש",
};

function describe(c) {
  const bits = [];
  if (c.parts?.length) bits.push(`פגישת ${c.parts.map(p => PLAN_PART_LABELS[p] || p).join(" + ")}`);
  if (c.messages?.length) bits.push(c.messages.join("; "));
  if (c.open_request) bits.push("בקשה פתוחה — עוד לא קבע/ה");
  return bits.join(" · ");
}

function meetingText(m) {
  const held = m.status === "completed" ? "התקיימה" : "נקבעה";
  return `${held} ${formatDateDMY(m.date)} · ${MEETING_SERVICE_TYPE_LABELS[m.service_type] || ""}${m.advisors?.length ? ` · ${m.advisors.join(", ")}` : ""}`;
}

export default function RoundConflictsModal({ conflicts, intro, saveLabel, backLabel, busy, error, onSave, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [decisions, setDecisions] = useState({});
  const [query, setQuery] = useState("");

  const groups = useMemo(() => {
    const out = [];
    for (const { kind, title } of KINDS) {
      const byTask = {};
      for (const c of conflicts) if (c.kind === kind) (byTask[c.task_id] ||= []).push(c);
      for (const items of Object.values(byTask)) out.push({ key: `${kind}-${items[0].task_id}`, kind, title, taskName: items[0].task_name, items });
    }
    return out;
  }, [conflicts]);

  const q = query.trim();
  const matches = c => !q || `${c.school_name || ""} ${c.symbol || ""} ${c.task_name || ""}`.includes(q);
  const left = conflicts.filter(c => !decisions[c.id]).length;

  function decide(items, value) {
    setDecisions(prev => ({ ...prev, ...Object.fromEntries(items.map(c => [c.id, value])) }));
  }

  function exportExcel() {
    const ws = XLSX.utils.json_to_sheet(conflicts.map(c => ({
      "משימה": c.task_name, "סוג": KINDS.find(k => k.kind === c.kind)?.title, "בית ספר": c.school_name || "", "סמל": c.symbol || "",
      "פירוט": describe(c), "פגישות": c.meetings.map(meetingText).join(" | "),
    })));
    ws["!views"] = [{ RTL: true }];
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, "בעיות");
    XLSX.writeFile(wb, "בעיות בסבב.xlsx");
  }

  return (
    <div className="fixed inset-0 z-[90] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-conflicts-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl max-h-[90vh] flex flex-col text-sm">
        <div className="px-6 py-4 border-b border-slate-100 flex flex-col gap-1">
          <h2 id="round-conflicts-title" className="text-lg font-bold text-slate-800">בעיות — המשימות והסבב לא תואמים ({conflicts.length})</h2>
          <p className="text-slate-600">{intro}</p>
          <p className="text-xs text-slate-500">פגישות שכבר נקבעו לא נמחקות ולא מבוטלות, בכל בחירה.</p>
        </div>
        <div className="px-6 pt-3 flex flex-wrap items-center gap-2">
          <label htmlFor="round-conflicts-search" className="sr-only">חיפוש בית ספר או משימה</label>
          <input id="round-conflicts-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש בית ספר, סמל או משימה"
            className="border border-slate-300 rounded-lg px-3 py-1.5 flex-1 min-w-[180px]" />
          <button type="button" onClick={exportExcel} className="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200">ייצוא לאקסל</button>
        </div>
        <div className="flex-1 overflow-y-auto px-6 py-4 flex flex-col gap-4">
          {groups.map(g => {
            const items = g.items.filter(matches);
            if (!items.length) return null;
            return (
              <section key={g.key} aria-label={`${g.title} — ${g.taskName}`} className="border border-slate-200 rounded-xl">
                <div className="bg-slate-50 rounded-t-xl px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-bold text-slate-800">{g.title}</span>
                    <span className="block text-xs text-slate-600">משימה: {g.taskName} · {g.items.length} {g.items[0].school_id ? "בתי ספר" : ""}</span>
                    <span className="block text-xs text-slate-500">"התאם לסבב": {ALIGN_EFFECT[g.kind]}.</span>
                  </div>
                  <div className="flex gap-1.5">
                    <button type="button" onClick={() => decide(items, "align")} className="text-xs px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-100">התאם את כולם לסבב</button>
                    <button type="button" onClick={() => decide(items, "keep")} className="text-xs px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-100">השאר את כולם כחריגים</button>
                  </div>
                </div>
                <ul className="divide-y divide-slate-100">
                  {items.map(c => (
                    <li key={c.id} className="px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        {c.school_name && <span className="font-medium text-slate-800">{c.school_name}{c.symbol ? ` (${c.symbol})` : ""}</span>}
                        {describe(c) && <span className="block text-xs text-slate-600">{describe(c)}</span>}
                        {c.meetings.map(m => (
                          <a key={m.id} href={`/school/${c.school_id}?tab=meetings`} target="_blank" rel="noreferrer"
                            className="block text-xs text-blue-700 hover:underline">{meetingText(m)}</a>
                        ))}
                      </div>
                      <fieldset className="flex gap-3 shrink-0">
                        <legend className="sr-only">מה לעשות עם {c.school_name || c.task_name}</legend>
                        {[["align", "התאם לסבב"], ["keep", "השאר במשימה כחריג"]].map(([v, l]) => (
                          <label key={v} htmlFor={`${c.id}-${v}`} className="flex items-center gap-1 text-xs cursor-pointer">
                            <input id={`${c.id}-${v}`} type="radio" name={c.id} checked={decisions[c.id] === v} onChange={() => decide([c], v)} className="accent-blue-600" />
                            {l}
                          </label>
                        ))}
                      </fieldset>
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
        <div className="px-6 py-4 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <span role="status" className="text-xs text-slate-600">{left ? `נשארו ${left} להחלטה` : "הכול הוחלט"}</span>
          {error && <span role="alert" className="text-xs text-red-600">{error}</span>}
          <div className="flex gap-2">
            <button type="button" disabled={busy || left > 0} onClick={() => onSave(decisions)}
              className="px-4 py-2 rounded-xl bg-blue-600 text-white disabled:opacity-40">{busy ? "שומר…" : saveLabel}</button>
            <button type="button" disabled={busy} onClick={onClose} className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-50">{backLabel}</button>
          </div>
        </div>
      </div>
    </div>
  );
}

export const CHANGE_INTRO = "השינוי עוד לא נשמר. הדברים הבאים נמצאים במשימות של הסבב, אבל ההגדרות החדשות של הסבב כבר לא כוללות אותם. בחרו מה לעשות עם כל אחד.";

// A save of the round that may be refused over its tasks: run(resolutions) sends it; when refused,
// the window opens and sends it again with the decisions (or with newly found conflicts asked too).
// Returns { save, modal }: save(run, onDone, onError).
export function useRoundSave() {
  const [pending, setPending] = useState(null); // { run, onDone, onError, conflicts, busy, error }

  async function attempt(p, resolutions) {
    try {
      const res = await p.run(resolutions);
      setPending(null);
      p.onDone(res);
    } catch (err) {
      const conflicts = roundConflictsOf(err);
      if (conflicts) {
        setPending({ ...p, conflicts, decided: resolutions || {}, busy: false, error: resolutions ? "נוספו בעיות חדשות מאז — יש להחליט גם עליהן." : "" });
      } else if (p.conflicts) {
        setPending({ ...p, busy: false, error: "השמירה נכשלה — נסו שוב." });
      } else {
        p.onError(err);
      }
    }
  }

  const modal = pending?.conflicts ? (
    <RoundConflictsModal key={pending.conflicts.map(c => c.id).join()} conflicts={pending.conflicts} intro={CHANGE_INTRO}
      saveLabel="שמור את הסבב" backLabel="חזור לעריכת הסבב בלי לשמור" busy={pending.busy} error={pending.error}
      onSave={decisions => { const p = { ...pending, busy: true, error: "" }; setPending(p); attempt(p, { ...pending.decided, ...decisions }); }}
      onClose={() => { const p = pending; setPending(null); p.onCancel?.(); }} />
  ) : null;

  return { save: (run, onDone, onError, onCancel) => attempt({ run, onDone, onError, onCancel }, null), modal };
}
