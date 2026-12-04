import { useMemo, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { ColumnHeaderFilter, buildRowComparator, passesAllColumnFilters } from "../table/columnFilters";
import { MONTH_NAMES, PLAN_PART_LABELS } from "./roundsShared";
import { MEETING_SERVICE_TYPE_LABELS } from "../tasks/taskShared";

// "צור משימה לסבב": what each school will be asked, laid out like the "תקינים" table of the round's
// "כמה פגישות" step (RoundPlanStep) — a row per school, a column group per month, a column per
// part, each cell the number of meetings requested (and how many in person). Built from
// POST /tasks/round-requests-preview (the send path itself, as a dry run).
//
// "התאמת פגישות" makes a row's numbers editable: fewer = this task only (caps → the task's
// meeting_overrides[sid].request_caps; the round still counts the rest as missing); more = a change
// to the round itself, only after the manager confirms it (onRaise).

const PART_ORDER = ["gefen", "current", "district", "takuma"];
// The parts a request's meeting type counts for — a combined גפן+שוטף meeting shows under both.
const TYPE_PARTS = { gefen: ["gefen"], current: ["current"], district: ["district"], takuma: ["takuma"], gefen_current: ["gefen", "current"] };
const WHOLE_ROUND = "*"; // requests not tied to a month (a missed meeting, a round with no months)

const SKIP_TEXT = {
  booked: "כבר קבע את כל הפגישות שחסרו לו — לא תישלח בקשה.",
  self_scheduled: "היועץ קובע בעצמו את הפגישות שלו — לא תישלח בקשה.",
  advisor_pending: "היועץ המלווה טרם הוגדר — לא תישלח בקשה עד שיוגדר יועץ בכרטיס.",
  incomplete_meeting_config: "אי אפשר לבנות לו קישור כרגע — הבדיקה ביצירת המשימה תסביר מה חסר.",
};

const shortDate = d => (d ? `${d.slice(8, 10)}/${d.slice(5, 7)}` : "");
const monthLabel = m => (m === WHOLE_ROUND ? "כל הסבב" : MONTH_NAMES[m]);

// The round's months, each clipped to the round's dates (like the setup step's column groups).
function roundMonths(start, end) {
  const out = [];
  let y = Number(start.slice(0, 4));
  let m = Number(start.slice(5, 7));
  for (let i = 0; i < 24; i += 1) {
    const mm = String(m).padStart(2, "0");
    const first = `${y}-${mm}-01`;
    const last = `${y}-${mm}-${String(new Date(y, m, 0).getDate()).padStart(2, "0")}`;
    if (first > end) break;
    out.push({ month: mm, start: first < start ? start : first, end: last > end ? end : last });
    m += 1;
    if (m > 12) { m = 1; y += 1; }
  }
  return out;
}

// "הסר מהמשימה" asks first — a stray click would quietly leave a school without its request.
function RemoveDialog({ row, onConfirm, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="remove-school-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-3 text-sm">
        <h2 id="remove-school-title" className="text-base font-bold text-slate-800">להסיר את {row.school_name} מהמשימה?</h2>
        <p>בית הספר לא יקבל במשימה הזו בקשה לקבוע את הפגישות שלו.</p>
        <p className="text-slate-600 text-xs">
          הסבב לא משתנה: הפגישות שלו עדיין נחשבות חסרות, ויוצעו שוב ביצירת המשימה הבאה לסבב.
          {" "}עד יצירת המשימה אפשר להחזיר אותו — "החזר" ברשימה שמתחת לטבלה.
        </p>
        <div className="flex flex-wrap gap-2 justify-end pt-1">
          <button type="button" onClick={onConfirm} className="px-4 py-2 rounded-xl bg-red-600 text-white">כן, להסיר</button>
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-slate-500 hover:bg-slate-50">ביטול</button>
        </div>
      </div>
    </div>
  );
}

// "Raise above the round?" — what changes, and that it changes the round itself, right away.
function RaiseDialog({ ask, busy, error, onConfirm, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="raise-round-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-3 text-sm">
        <h2 id="raise-round-title" className="text-base font-bold text-slate-800">יותר פגישות ממה שנקבע בסבב</h2>
        <p>
          לפי הגדרות הסבב, <b>{ask.schoolName}</b> צריך לקבוע עוד <b>{ask.from}</b> פגישות {ask.typeLabel} ב{monthLabel(ask.month)}.
          {" "}לעדכן את הגדרות הסבב כך שיבקשו ממנו <b>{ask.to}</b>?
        </p>
        <ul className="list-disc pr-5 text-slate-600 text-xs flex flex-col gap-1">
          <li>השינוי נשמר בסבב מיד — הוא ייספר גם במסך הסבב ובבדיקת השעות של היועצים, גם אם לא תיצרו את המשימה.</li>
          <li>הפגישות שנוספות יהיו מרחוק. כדי שפגישה תהיה פיזית צריך גם יום שטח — "עריכת ימי השטח" במסך הסבב.</li>
        </ul>
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex flex-wrap gap-2 justify-end pt-1">
          <button type="button" disabled={busy} onClick={onConfirm} className="px-4 py-2 rounded-xl bg-blue-600 text-white disabled:opacity-50">
            {busy ? "שומר…" : "כן, לעדכן את הסבב"}
          </button>
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-slate-500 hover:bg-slate-50">ביטול</button>
        </div>
      </div>
    </div>
  );
}

export default function RoundRequestsTable({
  round, plan, rows, removed, preview, refreshing = false, names, caps = {}, onCapChange, onRaise, onRemove, onRestore,
}) {
  // Header filter / sort, like the home screen's table (components/table/columnFilters).
  const [columnFilters, setColumnFilters] = useState({});
  const [sortSpecs, setSortSpecs] = useState([]);
  const [openFilterKey, setOpenFilterKey] = useState(null);
  const [removeAsk, setRemoveAsk] = useState(null); // the row waiting for "כן, להסיר"
  const [q, setQ] = useState("");
  const [editing, setEditing] = useState(() => new Set()); // school ids whose numbers are open for editing
  const [raiseAsk, setRaiseAsk] = useState(null); // {schoolId, schoolName, month, parts, typeLabel, capKey, from, to}
  const [raiseBusy, setRaiseBusy] = useState(false);
  const [raiseError, setRaiseError] = useState("");
  const [notice, setNotice] = useState("");
  // A raise adds to the round's own months of the part (school_plan[sid][part].months). A part
  // counted as one total for the whole round (no months) is never turned into months from here —
  // that would replace its total with the one month typed.
  const hasMonths = (sid, part) => {
    const m = plan?.[sid]?.[part]?.months;
    return !!m && typeof m === "object" && Object.keys(m).length > 0;
  };

  // {school_id: {cells: {"MM|part": {n, physical, type, advisors:Set}}, skipped, coordinators, ranges, held}}
  const bySchool = useMemo(() => {
    const out = {};
    for (const r of rows) {
      const e = preview?.[r.school_id];
      if (!e) continue;
      const cells = {};
      for (const rg of e.ranges || []) {
        for (const part of TYPE_PARTS[rg.service_type] || []) {
          const c = cells[`${rg.round_month || WHOLE_ROUND}|${part}`] ||= { n: 0, physical: 0, type: rg.service_type, advisors: new Set() };
          c.n += 1;
          if (rg.meeting_type === "physical") c.physical += 1;
          for (const a of rg.advisor_ids || []) c.advisors.add(a);
        }
      }
      out[r.school_id] = { cells, skipped: e.skipped, coordinators: e.coordinators, ranges: e.ranges || [], held: e.held_months || [] };
    }
    return out;
  }, [rows, preview]);

  const allRanges = Object.values(bySchool).flatMap(x => x.ranges);
  const partCols = PART_ORDER.filter(p => allRanges.some(rg => (TYPE_PARTS[rg.service_type] || []).includes(p))
    || rows.some(r => editing.has(r.school_id) && hasMonths(r.school_id, p)));
  const months = [
    ...roundMonths(round.start_date, round.end_date),
    ...(allRanges.some(rg => !rg.round_month) ? [{ month: WHOLE_ROUND, start: round.start_date, end: round.end_date }] : []),
  ];
  const cols = 3 + months.length * Math.max(partCols.length, 1) + 1;
  const matches = r => !q.trim() || `${r.school_name} ${r.symbol || ""}`.includes(q.trim());
  // Every column can be filtered and sorted: the school's details, and each month × part cell by
  // the number this task asks (a school that gets no request = blank).
  const colMeta = [
    { key: "school", label: "בית ספר", fmt: "text" },
    { key: "symbol", label: "סמל מוסד", fmt: "text" },
    { key: "service", label: "סוג שירות", fmt: "text" },
    ...months.flatMap(x => partCols.map(part => ({ key: `${x.month}|${part}`, label: `${PLAN_PART_LABELS[part]} — ${monthLabel(x.month)}`, fmt: "int" }))),
  ];
  const filterRows = rows.map(r => {
    const e = bySchool[r.school_id];
    const values = { school: r.school_name || "", symbol: r.symbol || "", service: MEETING_SERVICE_TYPE_LABELS[r.card_service_type] || "" };
    for (const x of months) {
      for (const part of partCols) {
        values[`${x.month}|${part}`] = !e || e.skipped ? null : (effective(r.school_id, x.month, part)?.n ?? 0);
      }
    }
    return { row: r, filterValues: values };
  });
  const byColumns = buildRowComparator(sortSpecs, colMeta);
  const shown = filterRows
    .filter(x => matches(x.row) && passesAllColumnFilters(x, columnFilters, colMeta))
    .sort(byColumns)
    .map(x => x.row);
  const filtersOn = Object.values(columnFilters).some(Boolean);
  function headerFilter(key) {
    return (
      <ColumnHeaderFilter colDef={colMeta.find(c => c.key === key)} columnFilters={columnFilters} setColumnFilters={setColumnFilters}
        sortSpecs={sortSpecs} setSortSpecs={setSortSpecs} openKey={openFilterKey} setOpenKey={setOpenFilterKey}
        baseDisplayRows={filterRows} allFilterMeta={colMeta} />
    );
  }
  const edge = i => (i === partCols.length - 1 ? "border-l-slate-300!" : "");

  // A cell as this task will ask it: the round's number cut to the task's cap (in person first).
  function effective(sid, month, part) {
    const c = bySchool[sid]?.cells[`${month}|${part}`];
    if (!c) return null;
    const cap = caps[sid]?.[`${month}|${c.type}`];
    const n = cap === undefined ? c.n : Math.min(cap, c.n);
    return { ...c, n, physical: Math.min(c.physical, n), capped: cap !== undefined && cap < c.n };
  }

  // The summary row: per column, meetings / in person / schools — over every row, whatever the search.
  const totals = {};
  let askedSchools = 0;
  let totalMeetings = 0;
  for (const r of rows) {
    const e = bySchool[r.school_id];
    if (!e || e.skipped) continue;
    let schoolMeetings = 0;
    const counted = new Set(); // a combined meeting is one meeting, though it shows in two columns
    for (const key of Object.keys(e.cells)) {
      const [month, part] = key.split("|");
      const c = effective(r.school_id, month, part);
      if (!c.n) continue;
      const t = totals[key] ||= { n: 0, physical: 0, schools: 0 };
      t.n += c.n;
      t.physical += c.physical;
      t.schools += 1;
      const meetingKey = `${month}|${c.type}`;
      if (!counted.has(meetingKey)) { counted.add(meetingKey); schoolMeetings += c.n; }
    }
    if (schoolMeetings) askedSchools += 1;
    totalMeetings += schoolMeetings;
  }
  const cappedSchools = rows.filter(r => Object.keys(caps[r.school_id] || {}).length).length;

  function changeCell(r, month, part, raw) {
    const c = bySchool[r.school_id]?.cells[`${month}|${part}`];
    // An empty גפן/שוטף cell of a school whose two meet together is one more combined meeting.
    const combined = (part === "gefen" || part === "current") && bySchool[r.school_id]?.ranges.some(rg => rg.service_type === "gefen_current");
    const type = c?.type || (combined ? "gefen_current" : part);
    const from = c?.n || 0;
    const to = Math.max(0, Number.parseInt(raw, 10) || 0);
    if (to <= from) {
      onCapChange(r.school_id, `${month}|${type}`, to === from ? null : to);
      return;
    }
    if (month === WHOLE_ROUND) {
      setNotice(`בעמודה "כל הסבב" אי אפשר לבקש יותר פגישות ממה שנקבע בסבב (${r.school_name}).`);
      return;
    }
    const typeParts = TYPE_PARTS[type] || [part];
    if (!typeParts.every(p => hasMonths(r.school_id, p))) {
      setNotice(`ב${r.school_name} מספר פגישות ה${typeParts.map(p => PLAN_PART_LABELS[p]).join(" וה")} בסבב לא מחולק לפי חודשים — אפשר להוסיף ב"עריכת הסבב".`);
      return;
    }
    setNotice("");
    setRaiseError("");
    setRaiseAsk({
      schoolId: r.school_id, schoolName: r.school_name, month, parts: typeParts,
      typeLabel: MEETING_SERVICE_TYPE_LABELS[type] || PLAN_PART_LABELS[part], capKey: `${month}|${type}`, from, to,
    });
  }

  async function confirmRaise() {
    setRaiseBusy(true);
    setRaiseError("");
    const ok = await onRaise(raiseAsk);
    setRaiseBusy(false);
    if (ok === "cancelled") {
      setRaiseAsk(null); // went back from the round's conflicts window — nothing was changed
    } else if (ok) {
      onCapChange(raiseAsk.schoolId, raiseAsk.capKey, null);
      setNotice(`הסבב עודכן: ${raiseAsk.schoolName} — ${raiseAsk.to} פגישות ${raiseAsk.typeLabel} ב${monthLabel(raiseAsk.month)}.`);
      setRaiseAsk(null);
    } else {
      setRaiseError("עדכון הסבב לא נשמר. נסו שוב.");
    }
  }

  function toggleEdit(sid) {
    setEditing(prev => {
      const next = new Set(prev);
      if (next.has(sid)) next.delete(sid); else next.add(sid);
      return next;
    });
  }

  function cell(r, month, part, i) {
    const key = `${month}-${part}`;
    const c = effective(r.school_id, month, part);
    const original = bySchool[r.school_id]?.cells[`${month}|${part}`];
    if (editing.has(r.school_id) && (c || (month !== WHOLE_ROUND && hasMonths(r.school_id, part)))) {
      const id = `req-${r.school_id}-${month}-${part}`;
      return (
        <td key={key} className={`px-1 py-1.5 text-center align-top ${c?.capped ? "bg-amber-50" : ""} ${edge(i)}`}>
          <label htmlFor={id} className="sr-only">{`${r.school_name}: פגישות ${PLAN_PART_LABELS[part]} ב${monthLabel(month)}`}</label>
          <input id={id} type="number" min={0} max={30} value={c?.n ?? 0}
            onChange={e => changeCell(r, month, part, e.target.value)}
            className="w-14 text-center text-sm border border-slate-400 rounded-md px-1 py-0.5" />
          {c?.capped && <span className="block text-[10px] text-amber-800 whitespace-nowrap">במקום {original.n} — רק במשימה הזו</span>}
          {c?.physical > 0 && <span className="block text-[10px] text-violet-800 whitespace-nowrap">🏫 {c.physical} פיזית</span>}
        </td>
      );
    }
    if (!c) return <td key={key} className={`px-1 py-2 text-center text-slate-300 ${edge(i)}`}><span aria-hidden="true">—</span><span className="sr-only">אין</span></td>;
    const advisors = [...c.advisors].map(a => names[a]).filter(Boolean).join(", ");
    return (
      <td key={key} title={advisors ? `יועץ: ${advisors}` : undefined}
        className={`px-1 py-2 text-center align-top ${c.capped ? "bg-amber-50" : c.physical ? "bg-violet-50/70" : ""} ${edge(i)}`}>
        <span className="block font-bold text-slate-800">{c.n}</span>
        {c.capped && <span className="block text-[10px] text-amber-800 whitespace-nowrap">במקום {original.n}</span>}
        {c.physical > 0 && (
          <span className="block text-[11px] text-violet-800 whitespace-nowrap">
            🏫 {c.physical === c.n ? "פיזית" : `${c.physical} פיזית · ${c.n - c.physical} מרחוק`}
          </span>
        )}
        {c.type === "gefen_current" && <span className="block text-[10px] text-slate-500">גפן+שוטף יחד</span>}
      </td>
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-3 flex-wrap">
        <span className="font-semibold text-slate-800">רשימת פגישות</span>
        <label htmlFor="round-requests-search" className="sr-only">חיפוש בית ספר</label>
        <input id="round-requests-search" value={q} onChange={e => setQ(e.target.value)} placeholder="חיפוש לפי שם או סמל מוסד..."
          className="text-sm border border-slate-300 rounded-lg px-3 py-1.5 bg-white w-64" />
        {/* Shown next to the title, so the table never moves while the list is read again. */}
        {refreshing && <span role="status" className="text-xs text-slate-500">מתעדכן…</span>}
        {(filtersOn || sortSpecs.length > 0) && (
          <button type="button" onClick={() => { setColumnFilters({}); setSortSpecs([]); }} className="text-xs text-blue-700 hover:underline">
            ניקוי סינון ומיון
          </button>
        )}
      </div>
      {notice && (
        <p role="status" className="text-xs bg-blue-50 text-blue-800 rounded-lg px-3 py-1.5 flex justify-between gap-2">
          {notice}<button type="button" aria-label="סגירת ההודעה" onClick={() => setNotice("")}>✕</button>
        </p>
      )}
      {cappedSchools > 0 && (
        <p className="text-xs text-amber-800">
          שיניתם את מספר הפגישות ב-{cappedSchools} בתי ספר — רק במשימה הזו. בסבב הן עדיין נחשבות חסרות, ויוצעו שוב ביצירת המשימה הבאה לסבב.
        </p>
      )}
      <div className="overflow-auto max-h-[55vh] rounded-xl border-2 border-emerald-700 bg-white">
        <table className="w-full text-sm bg-white border-separate border-spacing-0 [&_th]:border-b [&_td]:border-b [&_th]:border-l [&_td]:border-l [&_th]:border-slate-200 [&_td]:border-slate-200 [&_td:last-child]:border-l-0!">
          <thead className="bg-slate-100 text-slate-700 sticky top-0 z-10 [&_th]:border-b-slate-300!">
            <tr>
              <th scope="col" rowSpan={2} className="text-right px-2 py-2 align-bottom">
                <span className="inline-flex items-center gap-1">בית ספר {headerFilter("school")}</span>
              </th>
              <th scope="col" rowSpan={2} className="text-right px-2 py-2 align-bottom">
                <span className="inline-flex items-center gap-1">סמל מוסד {headerFilter("symbol")}</span>
              </th>
              <th scope="col" rowSpan={2} className="text-right px-2 py-2 align-bottom border-l-slate-300!">
                <span className="inline-flex items-center gap-1">סוג שירות {headerFilter("service")}</span>
              </th>
              {months.map(x => (
                <th key={x.month} scope="colgroup" colSpan={Math.max(partCols.length, 1)} className="px-2 pt-2 pb-1 text-center border-l-slate-300!">
                  <span className="block font-bold text-slate-800">{monthLabel(x.month)}</span>
                  <span className="block text-xs font-normal whitespace-nowrap"><bdi>{shortDate(x.start)}</bdi>–<bdi>{shortDate(x.end)}</bdi></span>
                </th>
              ))}
              <th scope="col" rowSpan={2} className="px-1 py-2 border-l-0!"><span className="sr-only">פעולות</span></th>
            </tr>
            <tr>
              {months.map(x => (partCols.length ? partCols : [null]).map((part, i) => (
                <th key={`${x.month}-${part}`} scope="col" className={`px-1 pb-2 text-center text-xs font-semibold ${edge(i)}`}>
                  {part ? <span className="inline-flex items-center gap-1">{PLAN_PART_LABELS[part]} {headerFilter(`${x.month}|${part}`)}</span> : ""}
                </th>
              )))}
            </tr>
          </thead>
          <tbody>
            {shown.map(r => {
              const e = bySchool[r.school_id];
              const isEditing = editing.has(r.school_id);
              const rowCaps = Object.keys(caps[r.school_id] || {}).length > 0;
              return (
                <tr key={r.school_id} className={isEditing ? "bg-blue-50/40" : "hover:bg-slate-50/80"}>
                  <th scope="row" className="text-right font-normal align-top px-2 py-2 min-w-[9rem]">
                    <span className="text-slate-800 font-medium">{r.school_name}</span>
                    {e?.coordinators?.length > 1 && (
                      <span className="block text-xs text-amber-700">
                        {e.coordinators.length} רכזים שונים ({e.coordinators.map(c => c.name || c.email).join(", ")}) — כל אחד יקבל מייל וקישור משלו.
                      </span>
                    )}
                    {e && e.ranges.length > 0 && !e.coordinators && (
                      <span className="block text-xs text-red-700">חסר רכז פגישות עם מייל — יתוקן בבדיקה שלפני יצירת המשימה.</span>
                    )}
                    {e?.held.length > 0 && (
                      <span className="block text-xs text-red-700">ליועץ חסר זמן ביומן בחלק מהחודשים — הבקשה תמתין לאישור ב"שעות ליועצים".</span>
                    )}
                  </th>
                  <td className="px-2 py-2 align-top text-slate-600">{r.symbol || "—"}</td>
                  <td className="px-2 py-2 align-top text-xs border-l-slate-300!">{MEETING_SERVICE_TYPE_LABELS[r.card_service_type] || "—"}</td>
                  {!e ? (
                    <td colSpan={cols - 4} className="px-2 py-2 text-xs text-slate-500">בונה את הפגישות של בית הספר…</td>
                  ) : e.skipped ? (
                    <td colSpan={cols - 4} className="px-2 py-2 text-xs text-slate-600">{SKIP_TEXT[e.skipped] || "לא תישלח בקשה."}</td>
                  ) : months.flatMap(x => (partCols.length ? partCols : [null]).map((part, i) => (part ? cell(r, x.month, part, i)
                    : <td key={`${x.month}-none`} className="px-1 py-2 text-center text-slate-300">—</td>)))}
                  <td className="px-2 py-2 align-top text-xs whitespace-nowrap">
                    {e && !e.skipped && (
                      <button type="button" onClick={() => toggleEdit(r.school_id)} aria-pressed={isEditing}
                        className="block text-blue-700 hover:underline">{isEditing ? "סיום התאמה" : "התאמת פגישות"}</button>
                    )}
                    {rowCaps && (
                      <button type="button" onClick={() => onCapChange(r.school_id, null, null)} className="block text-amber-800 hover:underline">
                        ביטול השינויים
                      </button>
                    )}
                    <button type="button" onClick={() => setRemoveAsk(r)} aria-label={`הסר את ${r.school_name} מהמשימה`}
                      className="block text-red-700 hover:underline">הסר מהמשימה</button>
                  </td>
                </tr>
              );
            })}
            {shown.length === 0 && (
              <tr><td colSpan={cols} className="px-3 py-6 text-center text-slate-500">{q ? "אין בית ספר בשם הזה." : "אין בתי ספר שיקבלו בקשה."}</td></tr>
            )}
          </tbody>
          {preview && (
            <tfoot className="bg-slate-100 text-slate-800 sticky bottom-0 z-10 [&_th]:border-t-2 [&_td]:border-t-2 [&_th]:border-t-slate-400! [&_td]:border-t-slate-400!">
              <tr>
                <th scope="row" className="text-right px-2 py-2 align-top">
                  <span className="block font-bold">סה"כ</span>
                  <span className="block text-xs font-normal">{askedSchools} בתי ספר יקבלו בקשה · {totalMeetings} פגישות</span>
                </th>
                <td />
                <td className="border-l-slate-300!" />
                {months.flatMap(x => (partCols.length ? partCols : [null]).map((part, i) => {
                  const t = part && totals[`${x.month}|${part}`];
                  return (
                    <td key={`sum-${x.month}-${part}`} className={`px-1 py-2 text-center align-top ${edge(i)}`}>
                      {t ? (
                        <>
                          <span className="block font-bold">{t.n}</span>
                          {t.physical > 0 && <span className="block text-[11px] text-violet-800 whitespace-nowrap">🏫 {t.physical} פיזית</span>}
                          <span className="block text-[11px] text-slate-500 whitespace-nowrap">{t.schools} בתי ספר</span>
                        </>
                      ) : <span className="text-slate-300">—</span>}
                    </td>
                  );
                }))}
                <td />
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      {removed.length > 0 && (
        <div className="text-xs text-slate-600 flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>הוסרו מהמשימה ({removed.length}):</span>
          {removed.map(r => (
            <span key={r.school_id} className="flex items-center gap-1">
              {r.school_name}
              <button type="button" onClick={() => onRestore(r.school_id)} aria-label={`החזר את ${r.school_name} למשימה`}
                className="text-blue-700 hover:underline">החזר</button>
            </span>
          ))}
          <span className="basis-full text-slate-500">הסרה מהמשימה לא משנה את הסבב: שם הם עדיין נחשבים "חסרה פגישה".</span>
        </div>
      )}
      {removeAsk && (
        <RemoveDialog row={removeAsk} onClose={() => setRemoveAsk(null)}
          onConfirm={() => { onRemove(removeAsk.school_id); setRemoveAsk(null); }} />
      )}
      {raiseAsk && (
        <RaiseDialog ask={raiseAsk} busy={raiseBusy} error={raiseError} onConfirm={confirmRaise}
          onClose={() => { if (!raiseBusy) setRaiseAsk(null); }} />
      )}
    </div>
  );
}
