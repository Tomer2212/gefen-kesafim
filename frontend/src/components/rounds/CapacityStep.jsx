import { Fragment, useEffect, useState } from "react";
import axios from "axios";
import { WeekSummary } from "../workHours/WorkHoursPanel";
import { MONTH_NAMES } from "./roundsShared";
import CapacityWhy from "./CapacityWhy";
import { ColumnHeaderFilter, buildRowComparator, describeColumnFilter, passesAllColumnFilters } from "../table/columnFilters";

// "היצע מול ביקוש" — the round setup's step after "ימי שטח" (a round by the work plan): per month
// and advisor, the hours of meetings the round asks of them against the time they have
// (POST /rounds/capacity-preview, backend/round_capacity.py). Remote meetings — and those of
// advisors who book their own, and other open requests — share the advisor's free calendar time;
// in-person meetings use the field days' hours. A shortage or a calendar that couldn't be read
// needs "ידוע לי" (acks, kept in the draft) before the round can be created — onStatus.

const hoursNum = m => Math.round((m / 60) * 10) / 10;
const hoursText = m => (hoursNum(m) === 1 ? "שעה אחת" : `${hoursNum(m)} שעות`);
const NEEDS_ACK = new Set(["short", "unknown"]);
const ackKey = (aid, month, kind) => `${aid}|${month}|${kind}`;
// What needs checking first: a shortage, a calendar not read, almost full, then fine.
const STATUS_ORDER = ["short", "unknown", "risk", "ok"];
const STATUS_LABELS = { short: "חסר", unknown: "לא ידוע", risk: "כמעט מלא", ok: "יש מספיק זמן" };
const CAP_COLUMNS = [
  { key: "advisor", label: "יועץ", fmt: "text" },
  { key: "kind", label: "סוג", fmt: "text" },
  { key: "demand", label: "שעות מבוקשות", fmt: "hours" },
  { key: "supply", label: "שעות פנויות", fmt: "hours" },
  { key: "status", label: "מצב", fmt: "text" },
];

// One line per kind: remote (+ "self" + other open requests, the same calendar) and physical.
function lines(advisor, month) {
  const rows = advisor.rows.filter(r => r.month === month);
  const out = [];
  const remote = rows.filter(r => r.kind === "remote" || r.kind === "self");
  if (remote.length) {
    out.push({
      kind: "remote", label: "פגישות מרחוק",
      round: remote.filter(r => r.kind === "remote").reduce((s, r) => s + r.demand_min, 0),
      self: remote.filter(r => r.kind === "self").reduce((s, r) => s + r.demand_min, 0),
      other: remote.reduce((s, r) => s + (r.other_demand_min || 0), 0),
      supply: remote[0].supply_min, status: remote[0].status,
      why: remote.find(r => r.why)?.why,
    });
  }
  const physical = rows.find(r => r.kind === "physical");
  if (physical) {
    out.push({ kind: "physical", label: "פגישות פיזיות", round: physical.demand_min, self: 0, other: 0, travel: physical.travel_min || 0,
      supply: physical.supply_min, status: physical.status, fieldDays: physical.field_days, why: physical.why });
  }
  return out.map(l => ({ ...l, demand: l.round + l.self + l.other }));
}

export function capacityLines(data) {
  return (data?.advisors || []).flatMap(a => (data.months || []).flatMap(m => lines(a, m.month).map(l => ({ ...l, aid: a.id, month: m.month }))));
}

// schoolIds = every school of the round (one whose advisors all book their own has no meetings here).
// calendarTaskId: the "לעדכן את היומן" person task sent in step 3 — who already marked it done.
// snapshot: show a stored check instead of computing one (the round dashboard's "שעות ליועצים" —
// read only: no "ידוע לי"; "לנסות שוב" = onRetry). overrides / onOverride(key, allow): a short line's
// "לאפשר שליחה בכל זאת" (requests of that advisor and month are held until then — 3ב-2א).
export default function CapacityStep({ body, meetings, schoolIds, hoursPerDay, acks = {}, setAcks, onStatus, calendarTaskId,
  snapshot, onRetry, overrides = {}, onOverride, onSimulate }) {
  const readOnly = snapshot !== undefined;
  const [fetched, setData] = useState(null);
  const data = readOnly ? snapshot : fetched;
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [month, setMonth] = useState(null);
  // The table's header filters / sort (columnFilters.jsx), like the other tables of the round setup.
  const [filters, setFilters] = useState({});
  const [sort, setSort] = useState([]);
  const [openFilter, setOpenFilter] = useState(null);
  const [whyOpen, setWhyOpen] = useState(null); // the ackKey of the line whose "למה?" is open
  const key = JSON.stringify([body, meetings, schoolIds, hoursPerDay]);
  const [calendarDone, setCalendarDone] = useState(null); // {advisorId: bool} of the calendar task
  useEffect(() => {
    if (!calendarTaskId) return;
    axios.get(`/person-tasks/${calendarTaskId}`).then(r => {
      const out = {};
      for (const t of r.data.targets || []) for (const id of t.assignee_ids || []) out[id] = out[id] || !!t.completed;
      setCalendarDone(out);
    }).catch(() => {});
  }, [calendarTaskId, reload]);

  useEffect(() => {
    if (readOnly) return undefined;
    let stale = false;
    setError("");
    onStatus?.({ ok: false, loading: true });
    axios.post("/rounds/capacity-preview", { ...body, school_ids: schoolIds || Object.keys(meetings), meetings, hours_per_day: Number(hoursPerDay) || 6 })
      .then(r => { if (!stale) setData(r.data); })
      .catch(() => { if (!stale) { setError("טעינת הבדיקה נכשלה."); setData(null); onStatus?.({ ok: false, loading: false }); } });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, reload]);

  const all = capacityLines(data);
  const open = l => NEEDS_ACK.has(l.status) && !acks[ackKey(l.aid, l.month, l.kind)];
  useEffect(() => {
    if (!data) return;
    onStatus?.({
      ok: !all.some(open), loading: false,
      short: all.filter(l => l.status === "short").length, unknown: all.filter(l => l.status === "unknown").length,
      risk: all.filter(l => l.status === "risk").length, advisors: data.advisors.length,
      // The shortages accepted with "ידוע לי" — the round's daily check won't alert about them again.
      ackedShort: all.filter(l => l.status === "short" && acks[ackKey(l.aid, l.month, l.kind)]).map(l => ackKey(l.aid, l.month, l.kind)),
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, acks]);

  if (error) {
    return <p role="alert" className="text-red-700 bg-red-50 rounded-lg px-3 py-2">{error} <button type="button" className="underline" onClick={() => (readOnly ? onRetry?.() : setReload(n => n + 1))}>לנסות שוב</button></p>;
  }
  if (!data) return <p role="status" aria-label="בודק את היומנים" className="text-slate-500">בודק את היומנים של היועצים...</p>;
  if (!data.advisors.length) return <p className="text-slate-700">{readOnly ? "אין בסבב פגישות שעוד צריך לקבוע — אין מה לבדוק." : "אין בסבב פגישות שמבקשים מיועצים — אין מה לבדוק."}</p>;

  const wh = data.work_hours;
  const months = data.months.filter(m => all.some(l => l.month === m.month));
  const current = months.find(m => m.month === month) || months.find(m => all.some(l => l.month === m.month && open(l))) || months[0];
  const todo = m => all.filter(l => l.month === m && open(l)).length;
  const tabClass = (selected, ok) => `px-3 py-1 rounded-lg border-2 font-bold ${ok
    ? "border-emerald-700 bg-emerald-700 text-white"
    : selected ? "border-blue-600 bg-blue-50 text-blue-900" : "border-slate-200 bg-white text-slate-700"}
    ${selected && ok ? "ring-2 ring-blue-600 ring-offset-2" : ""}`;
  const names = Object.fromEntries(data.advisors.map(a => [a.id, a.name]));

  // All the month's advisors in one table: what needs checking first, then by name (unless sorted
  // from a header).
  const base = all.filter(l => l.month === current.month).map(l => ({
    l, filterValues: { advisor: names[l.aid] || "", kind: l.label, demand: l.demand, supply: l.supply, status: STATUS_LABELS[l.status] || "" },
  }));
  base.sort((a, b) => STATUS_ORDER.indexOf(a.l.status) - STATUS_ORDER.indexOf(b.l.status)
    || a.filterValues.advisor.localeCompare(b.filterValues.advisor, "he") || (a.l.kind === "remote" ? -1 : 1));
  let shown = base.filter(r => passesAllColumnFilters(r, filters, CAP_COLUMNS));
  if (sort.length) shown = [...shown].sort(buildRowComparator(sort, CAP_COLUMNS));
  const filterKeys = Object.keys(filters);
  const headCell = c => (
    <th key={c.key} scope="col" className="text-right px-2 py-2 whitespace-nowrap">
      <div className="inline-flex items-center gap-1">
        <span>{c.label}</span>
        <ColumnHeaderFilter colDef={c} columnFilters={filters} setColumnFilters={setFilters} sortSpecs={sort} setSortSpecs={setSort}
          openKey={openFilter} setOpenKey={setOpenFilter} baseDisplayRows={base} allFilterMeta={CAP_COLUMNS} />
      </div>
    </th>
  );

  return (
    <div className="flex flex-col gap-3">
      <p className="text-slate-700">
        כאן בודקים שליועצים יש מספיק זמן לפגישות שמבקשים מהם. לפגישות מרחוק נספר הזמן הפנוי ביומן Outlook
        בשעות העבודה של כל יועץ (<WeekSummary week={wh.days} />{wh.advisor_overrides > 0 && `, ו־${wh.advisor_overrides === 1 ? "חריגה אחת ליועץ" : `${wh.advisor_overrides} חריגות ליועצים`}`}), מהיום והלאה,
        בלי תאריכים חסומים, פגישות שכבר נקבעו וימי שטח. לפגישות פיזיות נספרות השעות של ימי השטח.
      </p>
      {!data.calendar_connected && (
        <p role="note" className="bg-amber-50 text-amber-900 rounded-lg px-3 py-2">יומן Outlook לא מחובר לארגון, ולכן אי אפשר לדעת כמה זמן פנוי יש ליועצים לפגישות מרחוק.</p>
      )}

      {months.length > 1 && (
        <div role="tablist" aria-label="חודשי הסבב" className="flex flex-wrap gap-2">
          {months.map(m => {
            const n = todo(m.month);
            return (
              <button key={m.month} role="tab" type="button" aria-selected={m.month === current.month} onClick={() => setMonth(m.month)}
                className={tabClass(m.month === current.month, n === 0)}>
                {MONTH_NAMES[m.month]}{n > 0 && <span className="text-red-600"> · {n} לבדיקה</span>}
              </button>
            );
          })}
        </div>
      )}

      <section aria-labelledby="cap-advisors" className="bg-white border border-black rounded-xl overflow-hidden">
        <h3 id="cap-advisors" className="font-bold text-slate-800 px-3 pt-3 pb-2">
          היועצים{months.length === 1 ? ` · ${MONTH_NAMES[current.month]}` : ""}
          {todo(current.month) > 0 && <span className="text-red-700 font-semibold"> · {todo(current.month)} לבדיקה</span>}
        </h3>
        {filterKeys.length > 0 && (
          <div role="group" aria-label="סינונים פעילים" className="flex flex-wrap items-center gap-2 px-3 py-2 bg-blue-50 border-y border-blue-100 text-sm">
            <span className="font-medium text-blue-800">סינונים פעילים · מוצגים {shown.length} מתוך {base.length}:</span>
            {filterKeys.map(fk => {
              const c = CAP_COLUMNS.find(x => x.key === fk);
              const summary = describeColumnFilter(filters[fk], c?.fmt, [...new Set(base.map(r => r.filterValues[fk]))]);
              return (
                <span key={fk} className="inline-flex items-center gap-1 pl-1 pr-2.5 py-0.5 rounded-full bg-white border border-blue-200 text-blue-800">
                  <span><span className="font-medium">{c?.label}</span>{summary && `: ${summary}`}</span>
                  <button type="button" onClick={() => setFilters(f => { const n = { ...f }; delete n[fk]; return n; })}
                    className="w-5 h-5 rounded-full hover:bg-blue-100 leading-none" aria-label={`הסר סינון: ${c?.label}`}>✕</button>
                </span>
              );
            })}
            <button type="button" onClick={() => setFilters({})} className="mr-auto text-blue-700 underline hover:text-blue-900">נקה סינון</button>
          </div>
        )}
        <div className="overflow-x-auto">
          <table className="w-full text-sm border-collapse [&_th]:border [&_td]:border [&_th]:border-slate-200 [&_td]:border-slate-200">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                {CAP_COLUMNS.filter(c => c.key !== "status").map(headCell)}
                <th scope="col" className="text-right px-2 py-2 w-40">ניצול</th>
                {headCell(CAP_COLUMNS.find(c => c.key === "status"))}
              </tr>
            </thead>
            <tbody>
              {shown.length === 0 && (
                <tr><td colSpan={6} className="px-3 py-6 text-center text-slate-500">אין יועצים שעונים על הסינון.</td></tr>
              )}
              {shown.map(({ l }) => {
                const name = names[l.aid] || "";
                const k = ackKey(l.aid, current.month, l.kind);
                const pct = l.supply ? Math.min(100, Math.round((l.demand / l.supply) * 100)) : l.demand ? 100 : 0;
                const bar = { ok: "bg-emerald-600", risk: "bg-amber-500", short: "bg-red-600", unknown: "bg-slate-400" }[l.status];
                const missing = l.supply == null ? 0 : l.demand - l.supply;
                const whyId = `why-${k.replace(/\|/g, "-")}`;
                // What the requested hours are made of — shown whenever they aren't this round's alone
                // (an advisor who books their own meetings must say why they're here).
                const parts = [[l.round, "בסבב הזה"], [l.other, "בקשות שנשלחו במשימות אחרות ועוד לא נקבעו"], [l.self, "פגישות שהיועץ קובע לעצמו"]].filter(([n]) => n > 0);
                return (
                  <Fragment key={k}>
                  <tr className={l.status === "short" ? "bg-red-50" : l.status === "unknown" ? "bg-slate-50" : ""}>
                    <th scope="row" className="text-right font-medium px-2 py-2 align-top">
                      {name}
                      {calendarDone && l.aid in calendarDone && (
                        <span className={`block text-xs font-normal ${calendarDone[l.aid] ? "text-emerald-800" : "text-amber-800"}`}>
                          {calendarDone[l.aid] ? "✓ אישר שהיומן מעודכן" : "עוד לא אישר שהיומן מעודכן"}
                        </span>
                      )}
                    </th>
                    <td className="px-2 py-2 align-top whitespace-nowrap">{l.label}</td>
                    <td className="px-2 py-2 align-top">
                      <b>{hoursText(l.demand)}</b>
                      {(parts.length > 1 || (parts.length === 1 && parts[0][1] !== "בסבב הזה")) && parts.map(([n, text]) => (
                        <span key={text} className="block text-xs text-slate-600">{text}: {hoursText(n)}</span>
                      ))}
                      {l.travel > 0 && <span className="block text-xs text-slate-600">כולל נסיעה בין פגישות: {hoursText(l.travel)}</span>}
                    </td>
                    <td className="px-2 py-2 align-top">
                      {l.supply == null ? "לא ידוע" : hoursText(l.supply)}
                      {l.kind === "physical" && <span className="block text-xs text-slate-600">{l.fieldDays === 1 ? "יום שטח אחד" : `${l.fieldDays || 0} ימי שטח`}</span>}
                    </td>
                    <td className="px-2 py-2 align-top">
                      <div className="h-3 rounded-full bg-slate-200 overflow-hidden" role="img" aria-label={l.supply == null ? "לא ידוע" : `${pct}% מהזמן הפנוי`}>
                        <div className={`h-full ${bar}`} style={{ width: `${pct}%` }} />
                      </div>
                      {l.supply != null && <span className="text-xs text-slate-600">{l.supply ? `${Math.round((l.demand / l.supply) * 100)}%` : "אין זמן פנוי"}</span>}
                    </td>
                    <td className="px-2 py-2 align-top min-w-[14rem]">
                      {l.status === "ok" && <span className="text-emerald-800">✓ יש מספיק זמן</span>}
                      {l.status === "risk" && <span className="text-amber-800">כמעט מלא: נשארות רק {hoursText(Math.max(0, l.supply - l.demand))} פנויות מעבר לפגישות.</span>}
                      {l.status === "short" && (
                        <span className="text-red-800">
                          חסרות {hoursText(missing)}.{" "}
                          {l.kind === "physical"
                            ? "אפשר: להוסיף יום שטח (שלב 6), להפוך פגישות למרחוק, או להעביר פגישות לחודש אחר (שלב 5)."
                            : "אפשר: לפנות זמן ביומן של היועץ, להעביר פגישות לחודש אחר (שלב 5), או להפוך פגישות לפיזיות ביום שטח."}
                        </span>
                      )}
                      {l.status === "unknown" && (
                        <span className="text-slate-800">
                          לא הצלחנו לקרוא את היומן של {name}, ולכן אי אפשר לדעת אם יש לו זמן.{" "}
                          <button type="button" className="underline text-blue-700" onClick={() => (readOnly ? onRetry?.() : setReload(n => n + 1))}>לנסות שוב</button>
                        </span>
                      )}
                      {readOnly && onOverride && l.status === "short" && (
                        overrides[k] ? (
                          <span className="block mt-1.5 text-slate-800">
                            ✓ שליחה מאושרת ({overrides[k].by_name || "מנהל"}, {new Date(overrides[k].at).toLocaleDateString("he-IL")}).{" "}
                            <button type="button" className="underline text-blue-700" onClick={() => onOverride(k, false, name, current.month)}>ביטול האישור</button>
                          </span>
                        ) : (
                          <span className="block mt-1.5">
                            <span className="block text-slate-700">בקשות חדשות לקבוע עם {name} בחודש הזה לא נשלחות לבתי הספר.</span>
                            <button type="button" className="mt-1 px-2.5 py-1 rounded-lg border border-red-600 text-red-700 bg-white hover:bg-red-50"
                              onClick={() => onOverride(k, true, name, current.month)}>
                              לאפשר שליחה בכל זאת
                            </button>
                          </span>
                        )
                      )}
                      {NEEDS_ACK.has(l.status) && !readOnly && (
                        <label className="flex items-center gap-2 mt-1.5 font-medium text-slate-900">
                          <input type="checkbox" checked={!!acks[k]} className="accent-blue-600"
                            aria-label={`${name}, ${l.label}: ידוע לי, להמשיך בכל זאת`}
                            onChange={e => {
                              setMonth(current.month); // stay on this month (the default would jump to the next one to check)
                              const on = e.target.checked;
                              setAcks(prev => { const n = { ...prev }; if (on) n[k] = true; else delete n[k]; return n; });
                            }} />
                          ידוע לי, להמשיך בכל זאת
                        </label>
                      )}
                      {readOnly && onSimulate && (l.status === "short" || l.status === "risk") && (
                        <button type="button" className="block mt-1.5 underline text-blue-700" onClick={() => onSimulate(l.aid, name, current.month)}>
                          לנסות פתרון ("מה אם")
                        </button>
                      )}
                      {readOnly && l.why && (
                        <button type="button" className="block mt-1.5 underline text-blue-700" aria-expanded={whyOpen === k} aria-controls={whyId}
                          onClick={() => setWhyOpen(o => (o === k ? null : k))}>
                          {whyOpen === k ? "להסתיר את ההסבר" : "למה?"}
                        </button>
                      )}
                    </td>
                  </tr>
                  {readOnly && l.why && whyOpen === k && (
                    <tr id={whyId} className="bg-white">
                      <td colSpan={6} className="px-3 py-2.5"><CapacityWhy why={l.why} name={name} /></td>
                    </tr>
                  )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
