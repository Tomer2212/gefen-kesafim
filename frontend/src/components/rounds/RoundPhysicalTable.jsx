import { MONTH_SHORT } from "../../constants/meetingPlan";
import { partMonths, partAnswer } from "./RoundPlanStep";
import { PLAN_PART_LABELS } from "./roundsShared";

// "פיזי או מרחוק" (RoundSetupScreen) — the round's schools that are asked for a meeting, one row each:
// mark the in-person ones, see the meetings each is asked for in the round (🏫 = in person in its
// plan), its advisors' field days inside the round's dates (a physical meeting is offered only on
// them), and — for a גפן+שוטף school with different גפן and שוטף advisors — who goes out to it
// (the question the creation window used to ask at the very end; it still does if this is skipped).
// preview = POST /rounds/physical-preview: {schools: Map(sid → parts), conflicts: Map(sid → {gefen, current}),
// advisors: {id: {name, field_days}}}; null while loading or after a failure.

export function visitorChoice(conflict, ids) {
  if (!ids?.length) return undefined;
  const g = conflict.gefen.some(a => ids.includes(a.id));
  const c = conflict.current.some(a => ids.includes(a.id));
  return g && c ? "both" : g ? "gefen" : c ? "current" : undefined;
}

export function visitorIds(conflict, choice) {
  return [
    ...(choice === "gefen" || choice === "both" ? conflict.gefen.map(a => a.id) : []),
    ...(choice === "current" || choice === "both" ? conflict.current.map(a => a.id) : []),
  ];
}

const names = list => list.map(a => a.name || "—").join(", ");

export default function RoundPhysicalTable({ schools, idSet, onToggle, preview, visitors, onChooseVisitor, attempted,
  planById, planAnswers, planPhysicalSet }) {
  const anyConflict = preview && schools.some(s => preview.conflicts.has(s.school_id));

  // "גפן: נוב׳ 1 🏫 · דצמ׳ 1" — from the "כמה פגישות" step in a round by plan; the parts only otherwise.
  function meetingsText(s) {
    const row = planById?.get(s.school_id);
    if (row) {
      return Object.keys(row.parts).map(part => {
        const p = row.parts[part];
        const pm = partMonths(row, part, planAnswers);
        const label = PLAN_PART_LABELS[part];
        if (!pm) {
          const { plannedIn } = partAnswer(row, part, planAnswers);
          return plannedIn ? `${label}: ${plannedIn}` : null;
        }
        const months = Object.entries(pm).filter(([, n]) => Number(n) > 0)
          .map(([m, n]) => `${MONTH_SHORT[m]}${Number(n) > 1 ? ` ×${n}` : ""}${p.physical_months?.includes(m) ? " 🏫" : ""}`);
        return months.length ? `${label}: ${months.join(", ")}` : null;
      }).filter(Boolean).join(" · ") || "—";
    }
    const parts = preview?.schools.get(s.school_id);
    return parts?.length ? parts.map(p => PLAN_PART_LABELS[p.part]).join(" · ") : "—";
  }

  // The advisors who go out to the school: its chosen visitors when asked, else every advisor of its meetings.
  function fieldAdvisors(s) {
    const conflict = preview?.conflicts.get(s.school_id);
    const chosen = conflict ? visitors[s.school_id] : null;
    if (conflict && !chosen?.length) return null; // who goes isn't chosen yet
    const ids = chosen?.length ? chosen : [...new Set((preview?.schools.get(s.school_id) || []).flatMap(p => p.advisor_ids))];
    return ids.map(id => ({ id, ...(preview?.advisors?.[id] || {}) }));
  }

  return (
    <div className="rounded-xl border border-slate-200 overflow-auto max-h-[28rem]">
      <table className="w-full text-sm text-right border-separate border-spacing-0 [&_th]:border-b [&_td]:border-b [&_th]:border-slate-200 [&_td]:border-slate-200">
        <thead className="bg-slate-100 text-slate-700 sticky top-0 z-10">
          <tr>
            <th scope="col" className="px-3 py-2 w-16">פיזי?</th>
            <th scope="col" className="px-3 py-2">בית ספר</th>
            <th scope="col" className="px-3 py-2">סמל מוסד</th>
            <th scope="col" className="px-3 py-2">הפגישות בסבב</th>
            {anyConflict && <th scope="col" className="px-3 py-2">מי מגיע לשטח</th>}
            <th scope="col" className="px-3 py-2">ימי שטח בתאריכי הסבב</th>
          </tr>
        </thead>
        <tbody>
          {schools.slice(0, 300).map(s => {
            const marked = idSet.has(s.school_id);
            const conflict = preview?.conflicts.get(s.school_id);
            const choice = conflict ? visitorChoice(conflict, visitors[s.school_id]) : undefined;
            const advisors = marked ? fieldAdvisors(s) : null;
            return (
              <tr key={s.school_id} className={marked ? "bg-blue-50/60" : "hover:bg-slate-50"}>
                <td className="px-3 py-2 align-top">
                  <input id={`physical-${s.school_id}`} type="checkbox" checked={marked} onChange={() => onToggle(s.school_id)} className="accent-blue-600 w-4 h-4" />
                </td>
                <th scope="row" className="px-3 py-2 align-top font-normal">
                  <label htmlFor={`physical-${s.school_id}`} className="cursor-pointer font-medium text-slate-800">{s.school_name}</label>
                  {s.city && <span className="block text-xs text-slate-600">{s.city}</span>}
                  {planPhysicalSet.has(s.school_id) && <span className="block text-xs text-amber-800"><span aria-hidden="true">🏫</span> פיזית בתוכנית</span>}
                </th>
                <td className="px-3 py-2 align-top whitespace-nowrap">{s.symbol || "—"}</td>
                <td className="px-3 py-2 align-top text-slate-800">{meetingsText(s)}</td>
                {anyConflict && (
                  <td className="px-3 py-2 align-top">
                    {marked && conflict ? (
                      <div role="radiogroup" aria-label={`מי מגיע ל${s.school_name}`}
                        className={`flex flex-wrap gap-1.5 ${attempted && !choice ? "rounded-lg ring-2 ring-red-400 p-1" : ""}`}>
                        {[["gefen", `${names(conflict.gefen)} (גפן)`], ["current", `${names(conflict.current)} (שוטף)`], ["both", "שניהם"]].map(([value, label]) => (
                          <button key={value} type="button" role="radio" aria-checked={choice === value} onClick={() => onChooseVisitor(s.school_id, value)}
                            className={`text-xs px-2 py-1 rounded-md border ${choice === value ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-slate-400 bg-white hover:bg-slate-50"}`}>
                            {label}
                          </button>
                        ))}
                      </div>
                    ) : <span className="text-slate-400">—</span>}
                  </td>
                )}
                <td className="px-3 py-2 align-top">
                  {!marked ? <span className="text-slate-400">—</span>
                    : !preview ? <span className="text-slate-500">—</span>
                    : advisors === null ? <span className="text-slate-600">בחרו קודם מי מגיע</span>
                    : !advisors.length ? <span className="text-slate-600">אין יועץ בכרטיס</span>
                    : (
                      <ul className="flex flex-col gap-0.5">
                        {advisors.map(a => (
                          <li key={a.id} className={a.field_days === 0 ? "text-amber-800 font-medium" : "text-slate-800"}>
                            {a.field_days === 0 && <span aria-hidden="true">⚠ </span>}
                            {a.name || "—"}: {a.field_days === undefined ? "—" : a.field_days === 0 ? "אין ימי שטח" : `${a.field_days} ימי שטח`}
                          </li>
                        ))}
                      </ul>
                    )}
                </td>
              </tr>
            );
          })}
          {!schools.length && (
            <tr><td colSpan={anyConflict ? 6 : 5} className="px-3 py-3 text-slate-500">אין בתי ספר להצגה.</td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
