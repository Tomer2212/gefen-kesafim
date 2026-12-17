import { useState } from "react";

// "יותר מיועץ מלווה אחד מאותו סוג" — the "which of them, or all" question for a list of schools,
// shared by the general task's problems window (TaskContactResolutionModal) and the round setup's
// "יועצים" step. Same wording and rule as TaskMeetingResolutionModal's own version (backend
// task_logic.chosen_default_advisors).
// items: [{schoolId, schoolName, q}] — q = {key, part_label, stage_scope, advisor_ids,
//   advisors: [{id, name}], chosen, from_filter, from_round}.
// picks: {`${schoolId}|${key}`: [advisor ids]} — answers given here (win over q.chosen).
// onChoose(items, ids): ids = null means "all of each question's own advisors".
const DIVISION_LABELS = { tichon: "תיכון", chativa: 'חט"ב' };

export const choiceKey = (schoolId, key) => `${schoolId}|${key}`;

export function openChoiceItems(items, picks) {
  return items.filter(it => !picks[choiceKey(it.schoolId, it.q.key)]?.length && !it.q.chosen?.length);
}

function names(q, ids) {
  return ids.map(id => q.advisors?.find(a => a.id === id)?.name || "יועץ").join(", ");
}

function describe(q, ids) {
  return ids.length === q.advisor_ids.length && ids.length > 1 ? `כלל היועצים המלווים (${names(q, ids)})` : names(q, ids);
}

function partLabel(q) {
  return `${q.part_label}${DIVISION_LABELS[q.stage_scope] ? ` — ${DIVISION_LABELS[q.stage_scope]}` : ""}`;
}

export default function AdvisorChoiceList({ items, picks, onChoose, disabled = false }) {
  const [changing, setChanging] = useState(() => new Set());
  if (!items.length) return null;
  const open = openChoiceItems(items, picks);
  const openSchools = new Set(open.map(it => it.schoolId)).size;
  const sameAdvisors = (a, b) => a.q.part === b.q.part && [...a.q.advisor_ids].sort().join() === [...b.q.advisor_ids].sort().join();

  function choose(list, ids) {
    onChoose(list, ids);
    setChanging(prev => {
      const next = new Set(prev);
      for (const it of list) next.delete(choiceKey(it.schoolId, it.q.key));
      return next;
    });
  }

  return (
    <div className="space-y-2">
      {openSchools > 1 && (
        <div className="flex items-center gap-1.5 flex-wrap bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
          <span className="text-xs text-slate-700">
            ל-<b>{openSchools}</b> בתי ספר מוגדר יותר מיועץ מלווה אחד מאותו סוג, וצריך לבחור עבור מי לקבוע את הפגישה. לכולם:
          </span>
          <button type="button" disabled={disabled} onClick={() => choose(open, null)}
            className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
            כלל היועצים המלווים — פגישה אחת עם כולם
          </button>
          <span className="text-xs text-slate-500">(או בחרו יועץ לכל בית ספר בנפרד, למטה)</span>
        </div>
      )}
      {items.map(it => {
        const { q } = it;
        const k = choiceKey(it.schoolId, q.key);
        const picked = picks[k]?.length ? picks[k] : q.chosen;
        if (picked?.length && !changing.has(k)) {
          const similar = open.filter(o => o !== it && sameAdvisors(o, it));
          return (
            <div key={k} className="bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2 space-y-1.5">
              <div className="flex items-center gap-2 flex-wrap text-xs text-emerald-800">
                <span aria-hidden="true" className="text-emerald-600 font-bold">✓</span>
                <span>
                  <b>{it.schoolName}</b>: פגישת {partLabel(q)} תיקבע עבור <b>{describe(q, picked)}</b>
                  {!picks[k]?.length && q.from_filter && " (לפי הסינון)"}
                  {!picks[k]?.length && q.from_round && " (נבחר קודם בסבב)"}
                </span>
                <button type="button" disabled={disabled} onClick={() => setChanging(prev => new Set(prev).add(k))}
                  className="text-blue-600 hover:underline disabled:opacity-50">
                  שנה
                </button>
              </div>
              {similar.length > 0 && (
                <button type="button" disabled={disabled}
                  onClick={() => choose(similar, picked.length === q.advisor_ids.length ? null : picked)}
                  className="text-xs px-2.5 py-1 rounded-lg font-medium bg-white border border-emerald-300 text-emerald-800 hover:bg-emerald-100 disabled:opacity-50">
                  החל את אותה בחירה גם על עוד {similar.length} {similar.length === 1 ? "בית ספר" : "בתי ספר"} עם אותם יועצים
                </button>
              )}
            </div>
          );
        }
        return (
          <div key={k} className="bg-white rounded-lg border border-amber-200 p-3 space-y-2">
            <p className="text-xs text-slate-700">
              לבית הספר <b>{it.schoolName}</b> מוגדרים <b>{q.advisor_ids.length} יועצים מלווים ל{q.part_label}</b>
              {DIVISION_LABELS[q.stage_scope] && <> (בפגישת ה{DIVISION_LABELS[q.stage_scope]})</>}. עבור מי לקבוע את הפגישה?
            </p>
            <div className="flex items-center gap-1.5 flex-wrap">
              {q.advisor_ids.map(id => (
                <button key={id} type="button" disabled={disabled} onClick={() => choose([it], [id])}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                  {names(q, [id])}
                </button>
              ))}
              <button type="button" disabled={disabled} onClick={() => choose([it], null)}
                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                כלל היועצים המלווים — פגישה אחת עם כולם
              </button>
              {changing.has(k) && (
                <button type="button" onClick={() => setChanging(prev => { const next = new Set(prev); next.delete(k); return next; })}
                  className="text-xs text-slate-500 hover:underline">
                  ביטול
                </button>
              )}
            </div>
            <p className="text-[11px] text-slate-500">בבחירת כלל היועצים, בית הספר יוכל לבחור רק מועדים שבהם כולם פנויים.</p>
          </div>
        );
      })}
    </div>
  );
}

// The picks after onChoose(list, ids) — null ids = each question's own advisors.
export function withChoice(picks, list, ids) {
  const next = { ...picks };
  for (const it of list) next[choiceKey(it.schoolId, it.q.key)] = ids || it.q.advisor_ids;
  return next;
}

// picks → {schoolId: {advisor_choices: {key: ids}}} merged into meeting_overrides-shaped data.
export function picksToOverrides(base, picks) {
  const out = { ...(base || {}) };
  for (const [k, ids] of Object.entries(picks)) {
    const [sid, key] = k.split("|");
    out[sid] = { ...out[sid], advisor_choices: { ...out[sid]?.advisor_choices, [key]: ids } };
  }
  return out;
}
