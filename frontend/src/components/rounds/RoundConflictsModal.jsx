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
  { kind: "requests", title: "בקשות שנשלחו והסבב כבר לא צריך" },
  { kind: "scheduled", title: "משימות מתוזמנות שחורגות מהסבב" },
  { kind: "closed", title: "משימות פעילות בסבב שנסגר" },
];

export const EXCEPTION_KIND_LABELS = {
  school: "בית ספר שאינו בסבב", parts: "פגישה שאינה בסבב", dates: "תאריכים מחוץ לסבב",
  closed: "המשימה ממשיכה אף שהסבב נסגר", scheduled: "משימה מתוזמנת החורגת מהסבב",
};

const ALIGN_EFFECT = {
  school: "הם לא יקבלו תזכורות, לא ייספרו במשימה, והקישור שנשלח אליהם ייחסם",
  parts: "הבקשה לפגישה תוסר מהמשימה ומהקישור",
  dates: "הקישור יציע רק תאריכים שבתוך הסבב",
  requests: "הבקשה תוסר מהמשימה ומהקישור. בית ספר שעדיין צריך פגישה יופיע בסבב כ\"חסרה פגישה ולא נשלחה בקשה\", ותוכלו לשלוח לו בקשה חדשה",
  scheduled: "התאריכים, החטיבות והיועצים הקובעים לעצמם יותאמו לסבב. אם סוג הפגישה אינו בסבב, המשימה לא תישלח",
  closed: "לא יישלחו תזכורות והקישורים ייחסמו, עד שהסבב ייפתח מחדש",
};

// Why a sent request no longer fits the round (round_requests.stale_requests → ranges[].why).
const WHY_TEXT = {
  not_needed: "הסבב כבר לא צריך את הפגישה הזו",
  division: "החטיבה שהסבב מבקש השתנתה",
  location: "הפגישה עברה בין פיזית למרחוק",
  days: "הימים או השעות שנבחרו לפגישה השתנו, והקישור עדיין מציע את הישנים",
  count: "הסבב מבקש פחות פגישות",
};

function describe(c) {
  const bits = [];
  if (c.parts?.length) bits.push(`פגישת ${c.parts.map(p => PLAN_PART_LABELS[p] || p).join(" + ")}`);
  if (c.messages?.length) bits.push(c.messages.join("; "));
  const whys = [...new Set((c.ranges || []).map(r => WHY_TEXT[r.why]).filter(Boolean))];
  if (whys.length) bits.push(whys.join("; "));
  if (c.open_request) bits.push("בקשה פתוחה — עוד לא קבע/ה");
  return bits.join(" · ");
}

function meetingText(m) {
  const held = m.status === "completed" ? "התקיימה" : "נקבעה";
  return `${held} ${formatDateDMY(m.date)} · ${MEETING_SERVICE_TYPE_LABELS[m.service_type] || ""}${m.advisors?.length ? ` · ${m.advisors.join(", ")}` : ""}`;
}

export default function RoundConflictsModal({ conflicts, intro, saveLabel, backLabel, busy, error, onSave, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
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
          <h2 id="round-conflicts-title" className="text-lg font-bold text-slate-800">השינוי בסבב ישפיע על המשימות שלו</h2>
          <p className="text-slate-600">{intro}</p>
          <p className="text-sm text-slate-500">פגישות שכבר נקבעו לא נמחקות, והן מופיעות כאן רק לידיעה. לבתי הספר לא יישלח מייל על השינוי.</p>
        </div>
        <div className="px-6 pt-3 flex flex-wrap items-center gap-2">
          <label htmlFor="round-conflicts-search" className="sr-only">חיפוש בית ספר או משימה</label>
          <input id="round-conflicts-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש בית ספר, סמל או משימה"
            className="border border-slate-300 rounded-lg px-3 py-1.5 flex-1 min-w-[180px]" />
          <button type="button" onClick={exportExcel} className="px-3 py-1.5 rounded-lg bg-green-50 text-green-700 border border-green-200 hover:bg-green-100">ייצוא לאקסל</button>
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
                    <span className="block text-sm text-slate-600">משימה: {g.taskName} · {g.items[0].school_id ? (g.items.length === 1 ? "בית ספר אחד" : `${g.items.length} בתי ספר`) : ""}</span>
                    <span className="block text-slate-700">מה יקרה: {ALIGN_EFFECT[g.kind]}.</span>
                  </div>
                </div>
                <ul className="divide-y divide-slate-100">
                  {items.map(c => (
                    <li key={c.id} className="px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        {c.school_name && <span className="font-medium text-slate-800">{c.school_name}{c.symbol ? ` (${c.symbol})` : ""}</span>}
                        {describe(c) && <span className="block text-sm text-slate-600">{describe(c)}</span>}
                        {c.meetings.map(m => (
                          <a key={m.id} href={`/school/${c.school_id}?tab=meetings`} target="_blank" rel="noreferrer"
                            className="block text-sm text-blue-700 hover:underline">{meetingText(m)}</a>
                        ))}
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
        <div className="px-6 py-4 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
          {error && <span role="alert" className="text-sm text-red-600">{error}</span>}
          <div className="flex gap-2">
            <button type="button" disabled={busy} onClick={() => onSave(Object.fromEntries(conflicts.map(x => [x.id, "align"])))}
              className="px-4 py-2 rounded-xl bg-blue-600 text-white disabled:opacity-40">{busy ? "שומר…" : saveLabel}</button>
            <button type="button" disabled={busy} onClick={onClose} className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-50">{backLabel}</button>
          </div>
        </div>
      </div>
    </div>
  );
}

export const CHANGE_INTRO = "השינוי עוד לא נשמר. המשימות של הסבב כבר ביקשו את הדברים הבאים, והסבב לא יכלול אותם יותר. אם תאשרו, הם יוסרו מהמשימות מיד.";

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
        setPending({ ...p, conflicts, decided: resolutions || {}, busy: false, error: resolutions ? "בינתיים נוספו דברים לרשימה. בדקו אותה ואשרו שוב." : "" });
      } else if (p.conflicts) {
        setPending({ ...p, busy: false, error: "השמירה נכשלה — נסו שוב." });
      } else {
        p.onError(err);
      }
    }
  }

  const modal = pending?.conflicts ? (
    <RoundConflictsModal key={pending.conflicts.map(c => c.id).join()} conflicts={pending.conflicts} intro={CHANGE_INTRO}
      saveLabel="לאשר ולשמור" backLabel="לחזור לעריכת הסבב" busy={pending.busy} error={pending.error}
      onSave={decisions => { const p = { ...pending, busy: true, error: "" }; setPending(p); attempt(p, { ...pending.decided, ...decisions }); }}
      onClose={() => { const p = pending; setPending(null); p.onCancel?.(); }} />
  ) : null;

  return { save: (run, onDone, onError, onCancel) => attempt({ run, onDone, onError, onCancel }, null), modal };
}
