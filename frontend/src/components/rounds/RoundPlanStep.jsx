import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { formatDateDMY, MEETING_SERVICE_TYPE_LABELS } from "../tasks/taskShared";
import { PLAN_TYPES, spreadPlan } from "../../constants/meetingPlan";
import { STATUS_LABELS } from "../../constants/meetingRules";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import MeetingPlanModal from "../meetingPlan/MeetingPlanModal";
import RowActionsMenu from "../RowActionsMenu";
import SchoolYearMeetingsModal from "./SchoolYearMeetingsModal";
import { PLAN_PART_LABELS, schoolTitle, useNarrow } from "./roundsShared";
import { ColumnHeaderFilter, buildRowComparator, describeColumnFilter, passesAllColumnFilters } from "../table/columnFilters";

// "כמה פגישות לכל בית ספר" — the step of a round "לפי תוכנית העבודה" (RoundSetupScreen). Each
// school's number of meetings in the round comes from its card's plan (POST /rounds/plan-preview);
// the manager only handles what the computer can't decide. One screen, two areas side by side with
// a draggable border: "תקינים" (right) and "דורשים התייחסות" (left) — schools with no number for a part
// (type one for this round, or set the card's plan in MeetingPlanModal; this blocks saving the round)
// or an open question (an unclear past meeting, answered through onDecide; meetings missing from
// before the round (offer); more than planned (lower or keep)). Its "בעיות" column lists them; the
// questions are answered in a window. A school leaves "דורשים התייחסות" only by its "אישור" button
// (placed), never by itself. Schools with nothing to ask are listed in a window. Secondary details
// (allocation, the card's plan, the year's meetings, the card) are in the row's ⋯.
// The table has a column group per month of the round (months = [{month, start, end}] from
// plan-preview) and, under it, a column per meeting type: each school's number of meetings of
// that type in that month. A request is sent per meeting, with the dates of its month.
// answers = {school_id: {part: {months, offer, ahead_seen}}} — only what the manager changed;
// months = {"MM": n} of the whole part. (planned_in = a total with no months, drafts from before.)

const MONTH_NAMES = {
  "09": "ספטמבר", "10": "אוקטובר", "11": "נובמבר", "12": "דצמבר", "01": "ינואר", "02": "פברואר",
  "03": "מרץ", "04": "אפריל", "05": "מאי", "06": "יוני", "07": "יולי", "08": "אוגוסט",
};
const shortDate = iso => { const [, m, d] = iso.split("-"); return `${Number(d)}.${Number(m)}`; };

// The part's numbers per month: what the manager set, else the server's (the card's plan, or what
// the round saved). null = none yet (no plan on the card).
export function partMonths(row, part, answers) {
  const a = answers[row.school_id]?.[part] || {};
  if (a.months !== undefined) return a.months;
  if (a.planned_in !== undefined) return null;
  return row.parts[part].months ?? null;
}

const sumMonths = months => Object.values(months).reduce((s, n) => s + (Number(n) || 0), 0);

export function partAnswer(row, part, answers) {
  const p = row.parts[part];
  const a = answers[row.school_id]?.[part] || {};
  const months = partMonths(row, part, answers);
  const plannedIn = months ? sumMonths(months) : a.planned_in !== undefined ? a.planned_in : p.planned_in;
  const offer = a.offer !== undefined ? a.offer : p.offer;
  return { plannedIn, offer, months };
}

export function partTotal(row, part, answers) {
  const p = row.parts[part];
  const { plannedIn, offer } = partAnswer(row, part, answers);
  if (plannedIn === null || plannedIn === undefined || plannedIn === "") return null;
  return Number(plannedIn) + (offer ? p.carried : 0);
}

// Parts still without a number (no plan on the card and nothing typed in) — they block saving.
export function missingParts(row, answers) {
  return Object.keys(row.parts).filter(part => {
    const { plannedIn } = partAnswer(row, part, answers);
    return plannedIn === null || plannedIn === undefined || plannedIn === "";
  });
}

// {type: meetings} the round asks of one school: per part, except that a combined meeting counts
// once — its shared meetings under "gefen_current", each part's own extra ones under that part
// (with the meetings missing from before the round that were asked).
export function rowMeetings(row, answers) {
  const out = {};
  const add = (k, n) => { if (n) out[k] = (out[k] || 0) + n; };
  const parts = Object.keys(row.parts);
  const both = combinedRow(row) && partMonths(row, "gefen", answers) && partMonths(row, "current", answers);
  for (const part of parts) {
    if (both && (part === "gefen" || part === "current")) continue;
    add(part, partTotal(row, part, answers) || 0);
  }
  if (both) {
    const g = partMonths(row, "gefen", answers), c = partMonths(row, "current", answers);
    for (const m of new Set([...Object.keys(g), ...Object.keys(c)])) {
      const a = Number(g[m] || 0), b = Number(c[m] || 0);
      add("gefen_current", Math.min(a, b));
      add("gefen", a - Math.min(a, b));
      add("current", b - Math.min(a, b));
    }
    const carried = part => (partAnswer(row, part, answers).offer ? row.parts[part].carried || 0 : 0);
    const cg = carried("gefen"), cc = carried("current");
    add("gefen_current", Math.min(cg, cc));
    add("gefen", cg - Math.min(cg, cc));
    add("current", cc - Math.min(cg, cc));
  }
  return out;
}

// A school whose גפן and שוטף are ONE combined meeting in this round (plan-preview's `combined`):
// the table shows them as one cell and both parts always get the same settings (🏫 and how many,
// field days, hours) — read merged, written to both (sameParts). Its numbers stay per part: what
// both have in a month is combined, the rest of each is a meeting of that part alone (the server's
// meeting_plan.combined_split).
export const combinedRow = row => !!row?.combined && !!row.parts?.gefen && !!row.parts?.current;
export function sameParts(row, part) {
  return combinedRow(row) && ["gefen", "current", "gefen_current"].includes(part) ? ["gefen", "current"] : [part];
}
const mergedOf = (row, part, read) => {
  const parts = sameParts(row, part);
  return parts.length > 1 ? parts.map(read) : null;
};

// What the server gets: every part's number and offer/defer answer.
// The months of a part held in person (🏫): what the manager marked, else what the round saved,
// else the card's 🏫 months — only months that still have a meeting of it.
export function partPhysical(row, part, answers) {
  const both = mergedOf(row, part, p => ownPhysical(row, p, answers));
  return both ? [...new Set(both.flat())].sort() : ownPhysical(row, part, answers);
}
function ownPhysical(row, part, answers) {
  const p = row.parts[part];
  const a = answers[row.school_id]?.[part] || {};
  const marked = a.physical !== undefined ? a.physical : (p.physical ?? p.physical_months ?? []);
  const months = partMonths(row, part, answers);
  return marked.filter(m => !months || Number(months[m]) > 0);
}

// How many of each 🏫 month's meetings are in person ({"MM": k}, never above the month's meetings):
// the count set for it; without one — all of them in a round saved before the count existed, else 1.
export function partPhysicalCounts(row, part, answers) {
  const both = mergedOf(row, part, p => ownPhysicalCounts(row, p, answers));
  if (!both) return ownPhysicalCounts(row, part, answers);
  const out = {};
  for (const counts of both) for (const [m, k] of Object.entries(counts)) out[m] = Math.max(out[m] || 0, k);
  return out;
}
function ownPhysicalCounts(row, part, answers) {
  const p = row.parts[part];
  const a = answers[row.school_id]?.[part] || {};
  const months = partMonths(row, part, answers);
  const counts = (a.physical !== undefined ? a.physical_counts : p.physical_counts) || {};
  const legacyAll = a.physical !== undefined ? a.physical_counts === undefined : Array.isArray(p.physical);
  const out = {};
  for (const m of ownPhysical(row, part, answers)) {
    const n = months ? Number(months[m]) || 0 : 1;
    const k = counts[m] != null ? Number(counts[m]) : legacyAll ? n : 1;
    out[m] = Math.max(1, Math.min(k, n));
  }
  return out;
}

// The answer for new 🏫 marks — every marked month keeps an explicit count (`counts` wins).
export function physicalPatch(row, part, answers, physical, counts = {}) {
  const current = partPhysicalCounts(row, part, answers);
  return { physical, physical_counts: Object.fromEntries(physical.map(m => [m, counts[m] ?? current[m] ?? 1])) };
}

// The field days each in-person month of a part may be booked on ({"MM": [dates]}, the "ימי שטח"
// board): what the manager assigned, else what the round saved.
// {"MM": [dates]} of both parts of a combined meeting together (the server reads them so too).
const unionDays = maps => {
  const out = {};
  for (const map of maps) for (const [m, ds] of Object.entries(map || {})) out[m] = [...new Set([...(out[m] || []), ...(ds || [])])].sort();
  return out;
};
const mergeHours = maps => {
  const out = {};
  for (const map of maps) for (const [m, byDay] of Object.entries(map || {})) out[m] = { ...(out[m] || {}), ...(byDay || {}) };
  return out;
};
export function partFieldDays(row, part, answers) {
  const both = mergedOf(row, part, p => ownFieldDays(row, p, answers));
  return both ? unionDays(both) : ownFieldDays(row, part, answers);
}
function ownFieldDays(row, part, answers) {
  const a = answers[row.school_id]?.[part] || {};
  return a.field_days !== undefined ? a.field_days : (row.parts[part].field_days || {});
}
// The dates offered to a meeting on the "ימי שטח" board (its row's dates) — the supply its
// field_days are picked from. Without one (older drafts/rounds): its field_days.
export function partFieldDayOffer(row, part, answers) {
  const both = mergedOf(row, part, p => ownFieldDayOffer(row, p, answers));
  return both ? unionDays(both) : ownFieldDayOffer(row, part, answers);
}
function ownFieldDayOffer(row, part, answers) {
  const a = answers[row.school_id]?.[part] || {};
  return a.field_day_offer ?? row.parts[part].field_day_offer ?? ownFieldDays(row, part, answers);
}
// Hours of those dates ({"MM": {"YYYY-MM-DD": ["HH:MM", "HH:MM"]}}): the row's, and the school's own.
export function partFieldDayOfferHours(row, part, answers) {
  const read = p => answers[row.school_id]?.[p]?.field_day_offer_hours ?? row.parts[p].field_day_offer_hours ?? {};
  const both = mergedOf(row, part, read);
  return both ? mergeHours(both) : read(part);
}
export function partFieldDayHours(row, part, answers) {
  const read = p => answers[row.school_id]?.[p]?.field_day_hours ?? row.parts[p].field_day_hours ?? {};
  const both = mergedOf(row, part, read);
  return both ? mergeHours(both) : read(part);
}
// One answer patch written to every part it belongs to (both parts of a combined meeting).
export function withPatch(answers, row, part, patch) {
  const sid = row.school_id;
  const mine = { ...(answers[sid] || {}) };
  for (const p of sameParts(row, part)) mine[p] = { ...(mine[p] || {}), ...patch };
  return { ...answers, [sid]: mine };
}

// The in-person meetings for the "ימי שטח" step: {school_id: {part: {months, physical, field_days, field_day_offer,
// field_day_offer_hours, field_day_hours}}}.
export function physicalMeetings(rows, answers, excludedIds) {
  const out = {};
  for (const row of rows) {
    if (excludedIds.has(row.school_id)) continue;
    for (const part of Object.keys(row.parts)) {
      const physical = partPhysical(row, part, answers);
      if (!physical.length) continue;
      out[row.school_id] = { ...(out[row.school_id] || {}), [part]: { months: partMonths(row, part, answers) || {}, physical,
        physical_counts: partPhysicalCounts(row, part, answers), field_days: partFieldDays(row, part, answers), field_day_offer: partFieldDayOffer(row, part, answers),
        field_day_offer_hours: partFieldDayOfferHours(row, part, answers), field_day_hours: partFieldDayHours(row, part, answers) } };
    }
  }
  return out;
}

export function planPayload(rows, answers, excludedIds) {
  const out = {};
  for (const row of rows) {
    if (excludedIds.has(row.school_id)) continue;
    const parts = {};
    for (const part of Object.keys(row.parts)) {
      const { plannedIn, offer, months } = partAnswer(row, part, answers);
      if (plannedIn === null || plannedIn === undefined || plannedIn === "") continue;
      parts[part] = { planned_in: Number(plannedIn), offer };
      if (months) parts[part].months = Object.fromEntries(Object.entries(months).filter(([, n]) => Number(n) > 0).map(([m, n]) => [m, Number(n)]));
      // Always sent: the round then marks each meeting as in person / remote (meeting_rounds.marked_physical).
      parts[part].physical = partPhysical(row, part, answers);
      parts[part].physical_counts = partPhysicalCounts(row, part, answers);
      parts[part].field_days = Object.fromEntries(Object.entries(partFieldDays(row, part, answers)).filter(([m]) => parts[part].physical.includes(m)));
      parts[part].field_day_offer = Object.fromEntries(Object.entries(partFieldDayOffer(row, part, answers)).filter(([m]) => parts[part].physical.includes(m)));
      parts[part].field_day_offer_hours = Object.fromEntries(Object.entries(partFieldDayOfferHours(row, part, answers)).filter(([m]) => parts[part].physical.includes(m)));
      parts[part].field_day_hours = Object.fromEntries(Object.entries(partFieldDayHours(row, part, answers)).filter(([m]) => parts[part].physical.includes(m)));
    }
    if (Object.keys(parts).length) out[row.school_id] = parts;
  }
  return out;
}

// Every question about one school: {part, kind, open, soft, ...}. open = still waiting for an answer.
// soft = a past meeting still "נקבעה": answered by setting the meeting's own status (under its row in
// the meetings table). It never blocks — the school may be confirmed without it, after a warning.
function clarifyItems(row, answers) {
  const out = [];
  const asked = new Set(); // a גפן+שוטף meeting is asked about under both parts — once is enough
  for (const [part, p] of Object.entries(row.parts)) {
    const a = answers[row.school_id]?.[part] || {};
    for (const q of p.questions || []) {
      if (asked.has(q.id)) continue;
      asked.add(q.id);
      out.push({ part, kind: "meeting", q, open: true, soft: q.status === "scheduled", key: `q-${q.id}` });
    }
    if (p.carried > 0) out.push({ part, kind: "carried", open: a.offer === undefined, key: `c-${part}` });
    if (p.ahead > 0) out.push({ part, kind: "ahead", open: !a.ahead_seen && a.planned_in === undefined && a.months === undefined, key: `a-${part}` });
  }
  return out;
}

const ACADEMIC_ORDER = ["09", "10", "11", "12", "01", "02", "03", "04", "05", "06", "07", "08"];
// The card's work plan for the whole year of one part ({"MM": n}, plan-preview's card_year).
const cardYear = (row, part) => row.card_year?.[part] || null;
const yearTotal = months => Object.values(months || {}).reduce((s, n) => s + (Number(n) || 0), 0);
// The months of a part's work plan, in words ("נובמבר, מרץ, יולי").
export function planMonthsText(row, part) {
  const y = cardYear(row, part);
  const list = ACADEMIC_ORDER.filter(m => Number(y?.[m]) > 0).map(m => MONTH_NAMES[m]);
  return list.length ? list.join(", ") : "אין פגישות בתוכנית העבודה";
}
// "כדאי לבדוק": a part the round asks whose yearly allocation on the card isn't what its work plan
// adds up to (either way) — a typing mistake in one of them is likely. No allocation / no plan = no check.
export function allocationMismatch(row) {
  return Object.keys(row.parts).filter(part => {
    const allocation = Number(row.allocations?.[part] ?? row.parts[part].allocation);
    const planned = yearTotal(cardYear(row, part));
    return cardYear(row, part) && allocation > 0 && planned > 0 && planned !== allocation;
  }).map(part => ({ part, allocation: Number(row.allocations?.[part] ?? row.parts[part].allocation), planned: yearTotal(cardYear(row, part)) }));
}
// The parts booked by advisors who schedule their own meetings that have a meeting in the round's months.
function selfPartsInRound(row, roundMonths) {
  return Object.keys(row.separate_parts || {}).filter(part => roundMonths.some(m => Number(cardYear(row, part)?.[m]) > 0));
}

// none | noplan | clarify | check / zero / self / zero_ok (0 meetings asked in the round) | flagged
// (moved to "דורשים התייחסות" by hand, flags = {school_id: reason}) | ok.
// 0 meetings: "check" = its allocation and work plan disagree (maybe a mistake — looked at one by one);
// "zero" = its work plan has no meeting in the round's months (confirmed by "אישור" / "אישור לכולם",
// or a number is typed in) — also any 0 school moved there by hand; "self" = its meetings in the round
// are all booked by advisors who schedule their own (nothing to ask — straight to "לא צריכים פגישה");
// "zero_ok" = confirmed as needing none. ctx = {zeroOk: {school_id: bool}, zeroDefault (an existing
// round: its 0 schools were confirmed when it was created), months: the round's "MM"s}.
export function schoolZone(row, answers, excludedIds, flags = {}, ctx = {}) {
  if (excludedIds.has(row.school_id) || !Object.keys(row.parts).length) return "none";
  if (missingParts(row, answers).length) return "noplan";
  if (clarifyItems(row, answers).some(i => i.open && !i.soft)) return "clarify";
  if (!Object.keys(row.parts).some(part => partTotal(row, part, answers) > 0)) {
    // zeroDefault = the schools an existing round already had (a school joining it now is looked at).
    const ok = ctx.zeroOk?.[row.school_id] ?? !!ctx.zeroDefault?.has?.(row.school_id);
    if (ok && flags[row.school_id] === undefined) return "zero_ok";
    if (allocationMismatch(row).length) return "check";
    if (flags[row.school_id] !== undefined) return "zero";
    if (selfPartsInRound(row, ctx.months || []).length) return "self";
    return "zero";
  }
  if (flags[row.school_id] !== undefined) return "flagged";
  return "ok";
}
// Nothing left to do about the school: in "תקינים", or in "לא צריכים פגישה".
export const isSettled = zone => ["ok", "none", "self", "zero_ok"].includes(zone);
const isNoneZone = zone => ["none", "self", "zero_ok"].includes(zone);
const ZONE_ORDER = ["noplan", "clarify", "check", "zero", "flagged", "ok"];

// The border between the areas: the "תקינים" area's share in percent, remembered per browser.
const SPLIT_KEY = "roundPlanSplit";
const SPLIT_MIN = 25, SPLIT_MAX = 75, SPLIT_DEFAULT = 45;
const clampSplit = v => Math.max(SPLIT_MIN, Math.min(SPLIT_MAX, v));
const ORDERED_PARTS = ["gefen", "current", "district", "takuma"];

function noneReason(row, excludedIds, zone) {
  if (excludedIds.has(row.school_id)) return "הוצא מהסבב הזה.";
  if (zone === "zero_ok") {
    return `אין לו פגישה בתאריכי הסבב לפי תוכנית העבודה (${Object.keys(row.parts).map(part => `${PLAN_PART_LABELS[part]}: ${planMonthsText(row, part)}`).join(" · ")}).`;
  }
  if (zone === "self") {
    const others = Object.keys(row.parts).map(part => `${PLAN_PART_LABELS[part]}: אין פגישה בתאריכי הסבב`).join(" · ");
    return `${Object.entries(row.separate_parts || {}).map(([part, names]) => `${PLAN_PART_LABELS[part]} ייקבע מול ${(names || []).filter(Boolean).join(", ") || "היועץ"}`).join(" · ")} (קובעים לעצמם — שלב "יועצים"). ${others}.`;
  }
  const separate = Object.entries(row.separate_parts || {}).filter(([, names]) => names.some(Boolean));
  if (separate.length) {
    return `${separate.map(([part, names]) => `${PLAN_PART_LABELS[part]} ייקבע מול ${names.filter(Boolean).join(", ")}`).join(" · ")} (היועצים קובעים בעצמם — שלב "יועצים").`;
  }
  return row.card_service_type
    ? "היועצים שלו קובעים את הפגישות האלה בעצמם (שלב \"יועצים\"), או שהסבב לא צריך ממנו פגישה."
    : "בכרטיס שלו לא הוגדר סוג שירות לשנה הזו.";
}

// The tables' columns besides the months (filtered / sorted from their headers; shown per table by
// "עמודות להצגה", remembered per browser). The advisor columns follow the meeting types of the table.
const COLS_KEY = "roundPlanCols";
function planColumns(partCols) {
  return [
    { key: "name", label: "בית ספר", fmt: "text", always: true },
    { key: "symbol", label: "סמל מוסד", fmt: "text" },
    { key: "city", label: "עיר", fmt: "text", hidden: true },
    { key: "authority", label: "בעלות", fmt: "text", hidden: true },
    { key: "district", label: "מחוז", fmt: "text", hidden: true },
    { key: "service", label: "סוג שירות", fmt: "text" },
    ...partCols.map(part => ({ key: `advisor_${part}`, label: `יועץ מלווה ${PLAN_PART_LABELS[part]}`, fmt: "textMulti", part })),
  ];
}
const PROBLEMS_COL = { key: "problems", label: "בעיות", fmt: "textMulti", always: true };
function loadShownCols() {
  try { return JSON.parse(localStorage.getItem(COLS_KEY) || "{}") || {}; } catch { return {}; }
}

// "עמודות להצגה": checkboxes over the table (a portal, so the table's scroll box never cuts it).
function ColumnsMenu({ area, cols, isShown, onToggle }) {
  const [pos, setPos] = useState(null);
  const btn = useRef(null);
  const menu = useRef(null);
  useEffect(() => {
    if (!pos) return undefined;
    const close = e => { if (!menu.current?.contains(e.target) && !btn.current?.contains(e.target)) setPos(null); };
    const esc = e => { if (e.key === "Escape") { setPos(null); btn.current?.focus(); } };
    // It floats (fixed): when the table or the page scrolls, it follows its button.
    const onScroll = () => {
      const r = btn.current?.getBoundingClientRect();
      if (r) setPos(p => (p && (p.top !== r.bottom + 4 || p.left !== Math.max(8, r.left)) ? { top: r.bottom + 4, left: Math.max(8, r.left) } : p));
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    document.addEventListener("scroll", onScroll, true);
    menu.current?.querySelector("input")?.focus({ preventScroll: true });
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", esc);
      document.removeEventListener("scroll", onScroll, true);
    };
  }, [!!pos]); // eslint-disable-line react-hooks/exhaustive-deps
  function toggleOpen() {
    if (pos) return setPos(null);
    const r = btn.current.getBoundingClientRect();
    setPos({ top: r.bottom + 4, left: Math.max(8, r.left) });
  }
  return (
    <>
      <button ref={btn} type="button" onClick={toggleOpen} aria-expanded={!!pos} aria-haspopup="true"
        className="text-xs font-medium text-blue-700 hover:underline whitespace-nowrap">עמודות להצגה ▾</button>
      {pos && createPortal(
        <div ref={menu} role="group" aria-label="עמודות להצגה" dir="rtl" style={{ top: pos.top, left: pos.left }}
          className="fixed z-[80] bg-white border border-slate-300 rounded-lg shadow-lg p-2 flex flex-col gap-1 text-sm min-w-[12rem]">
          {cols.filter(c => !c.always).map(c => (
            <label key={c.key} htmlFor={`plancol-${area}-${c.key}`} className="flex items-center gap-2 px-1 py-0.5 rounded hover:bg-slate-50 cursor-pointer">
              <input id={`plancol-${area}-${c.key}`} type="checkbox" checked={isShown(c)} onChange={() => onToggle(c)} />
              {c.label}
            </label>
          ))}
        </div>, document.body)}
    </>
  );
}

// The ⋯ menu of a school's row: items = [[label, onClick]].
function SchoolRowMenu({ row, items }) {
  const [open, setOpen] = useState(false);
  const buttonRef = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  return (
    <>
      <button ref={buttonRef} type="button" onClick={() => setOpen(v => !v)} aria-label={`פעולות נוספות: ${row.school_name}`}
        aria-haspopup="menu" aria-expanded={open}
        className="text-slate-500 hover:text-slate-800 hover:bg-slate-100 rounded-lg w-7 h-7 flex items-center justify-center">
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
          <circle cx="5" cy="12" r="2" /><circle cx="12" cy="12" r="2" /><circle cx="19" cy="12" r="2" />
        </svg>
      </button>
      {open && (
        <RowActionsMenu anchorRef={buttonRef} onClose={close} className="text-sm border-black!">
          {items.map(([label, onClick, danger]) => (
            // block: inline buttons would be measured side by side, and the menu would be that wide.
            <button key={label} type="button" onClick={() => { setOpen(false); onClick(); }}
              className={`block w-full whitespace-nowrap text-right px-3 py-2 ${danger ? "text-red-700 hover:bg-red-50 border-t border-slate-200" : "text-slate-700 hover:bg-slate-50"}`}>{label}</button>
          ))}
        </RowActionsMenu>
      )}
    </>
  );
}

function SmallDialog({ id, title, subtitle, onClose, children }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={id} onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-xl flex flex-col max-h-[85vh] text-sm">
        <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-slate-100">
          <div>
            <h2 id={id} className="text-base font-bold text-slate-800">{title}</h2>
            {subtitle && <p className="text-slate-600">{subtitle}</p>}
          </div>
          <button type="button" onClick={onClose} className="text-sm px-3 py-1 rounded-lg border border-slate-300 hover:bg-slate-50">סגירה</button>
        </div>
        <div className="px-5 py-4 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
}

const ADD_LENGTHS = Array.from({ length: 16 }, (_, i) => (i + 1) * 15);

// "הוסף בכל זאת": a meeting type the school's card doesn't have, for this round only — its advisor
// (the card's advisors of that type by default, else anyone of the org) and length.
function AddPartDialog({ row, part, users, onAdd, onClose }) {
  const defaults = row.card_defaults?.[part] || {};
  const [advisor, setAdvisor] = useState(defaults.advisor_ids?.[0] || "");
  const [length, setLength] = useState(defaults.length || 60);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const people = [...users].sort((a, b) => (a.full_name || "").localeCompare(b.full_name || "", "he"));
  async function add() {
    setSaving(true);
    setErr("");
    try {
      await onAdd({ advisor_ids: [advisor], length });
      onClose();
    } catch {
      setErr("ההוספה נכשלה. נסו שוב.");
      setSaving(false);
    }
  }
  return (
    <SmallDialog id="add-part-title" title={`הוספת פגישת ${PLAN_PART_LABELS[part]} ל${row.school_name}`} subtitle="בסבב הזה בלבד" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <p className="text-slate-700">בכרטיס של בית הספר אין פגישות {PLAN_PART_LABELS[part]}. כאן מוסיפים אותן רק לסבב הזה — סוג השירות בכרטיס לא משתנה. ההוספה חלה על כל חודשי הסבב: אחריה כתבו בטבלה כמה פגישות בכל חודש (חודש בלי פגישות — 0).</p>
        <label htmlFor="add-part-advisor" className="flex flex-col gap-1 text-slate-800">
          מי היועץ בפגישות האלה?
          <select id="add-part-advisor" value={advisor} onChange={e => setAdvisor(e.target.value)} className="border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
            <option value="">בחרו יועץ</option>
            {people.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}{defaults.advisor_ids?.includes(u.id) ? " (בכרטיס)" : ""}</option>)}
          </select>
        </label>
        <label htmlFor="add-part-length" className="flex flex-col gap-1 text-slate-800">
          אורך פגישה
          <select id="add-part-length" value={length} onChange={e => setLength(Number(e.target.value))} className="border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
            {ADD_LENGTHS.map(m => <option key={m} value={m}>{m} דקות</option>)}
          </select>
        </label>
        {err && <p role="alert" className="text-red-700">{err}</p>}
        <span className="flex gap-2">
          <button type="button" disabled={!advisor || saving} onClick={add} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-50">
            {saving ? "מוסיף..." : "הוסף לסבב"}
          </button>
          <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white">ביטול</button>
        </span>
      </div>
    </SmallDialog>
  );
}

export default function RoundPlanStep({ rows, loading, error, answers, setAnswers, excludedIds, setExcludedIds, overlaps, attempted, onDecide, decideError, onRetry,
  academicYear, startDate, months = [], onSchoolChanged, flags = {}, setFlags, onTodoCount,
  canAddParts = false, partAdditions = {}, onPartAddition, orgUsers = [], zeroOk = {}, setZeroOk, zeroDefault = null }) {
  const narrow = useNarrow();
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState("todo"); // narrow screens: which of the two areas is shown
  // Where a school that needed handling is shown: {key: the schools of the table, map: {school_id:
  // "noplan"|"clarify"}}. It leaves "דורשים התייחסות" only by its "אישור" button — never by itself, so a
  // stray click or a typed digit never moves a school away.
  const [placed, setPlaced] = useState({ key: "", map: {} });
  const [questionsFor, setQuestionsFor] = useState(null); // {sid, ids} — the questions window; ids = the asked meetings when it opened
  const [flagFor, setFlagFor] = useState(null); // school id — "העבר ל'דורשים התייחסות'" window
  const [flagReason, setFlagReason] = useState("");
  const [excludeFor, setExcludeFor] = useState(null); // school id — "החרג בית ספר מהסבב" window
  const [confirmFor, setConfirmFor] = useState(null); // school ids — "אישור" while a soft question is open
  const [split, setSplit] = useState(() => {
    try { const v = Number(localStorage.getItem(SPLIT_KEY)); return v >= SPLIT_MIN && v <= SPLIT_MAX ? v : SPLIT_DEFAULT; } catch { return SPLIT_DEFAULT; }
  });
  const splitBoxRef = useRef(null);
  const [suggestions, setSuggestions] = useState({}); // {sid: {part: {MM: n}}} — "לפי ההקצאה", not applied yet
  const [suggestNote, setSuggestNote] = useState("");
  const [meetingsFor, setMeetingsFor] = useState(null);
  const [allocationFor, setAllocationFor] = useState(null); // school id
  const [noneOpen, setNoneOpen] = useState(false);
  const [planEdit, setPlanEdit] = useState(null); // {row, plan, allocations}
  const [planSaving, setPlanSaving] = useState(false);
  const [planError, setPlanError] = useState("");
  const [rowError, setRowError] = useState("");
  const [addPartFor, setAddPartFor] = useState(null); // {row, part, month} — the "הוסף בכל זאת" window
  // After "הוסף בכל זאת": the month's cell it was clicked in, to type the number there. Waits for the
  // window to close (its focus trap gives the focus back first) and for the reloaded row.
  const [focusCell, setFocusCell] = useState(null);
  const [extrasFor, setExtrasFor] = useState(null); // "sid-MM": the combined cell showing its "+ ... בלבד" counters
  // Each table its own header filters / sort; shown columns per table ({ok|todo: {key: bool}}).
  const [tableState, setTableState] = useState({ ok: { filters: {}, sort: [] }, todo: { filters: {}, sort: [] } });
  const [openFilter, setOpenFilter] = useState({ ok: null, todo: null });
  const [shownCols, setShownCols] = useState(loadShownCols);
  useEffect(() => { try { localStorage.setItem(COLS_KEY, JSON.stringify(shownCols)); } catch { /* private window */ } }, [shownCols]);
  useEffect(() => {
    if (!focusCell) return;
    const t = setTimeout(() => {
      const el = document.getElementById(focusCell);
      if (el) { el.focus(); el.scrollIntoView?.({ block: "nearest", inline: "nearest" }); }
      setFocusCell(null);
    }, 60);
    return () => clearTimeout(t);
  }, [focusCell, rows]);
  const orderRef = useRef({ key: null, rank: {}, next: 0 }); // the "דורשים התייחסות" order (see below)

  const overlapIds = useMemo(() => new Set((overlaps || []).flatMap(o => o.shared_school_ids)), [overlaps]);
  const zoneCtx = { zeroOk, zeroDefault, months: months.map(x => x.month) };
  const zoneOf = r => schoolZone(r, answers, excludedIds, flags, zoneCtx);
  // A 0 school ("zero" / "check") is confirmed by its own "אישור" — it then needs no meeting.
  const zeroish = r => ["zero", "check"].includes(schoolZone(r, answers, excludedIds, flags, zoneCtx));
  // Nothing wrong with it but (maybe) a hand move — its "אישור" may take it to "תקינים".
  const readyOf = r => schoolZone(r, answers, excludedIds, {}, zoneCtx) === "ok";
  const active = rows.filter(r => !excludedIds.has(r.school_id));
  const totalMeetings = active.reduce((sum, r) => sum + Object.values(rowMeetings(r, answers)).reduce((s, n) => s + n, 0), 0);
  const partCols = ORDERED_PARTS.filter(part => rows.some(r => r.parts[part]));
  useEffect(() => {
    try { localStorage.setItem(SPLIT_KEY, String(Math.round(split))); } catch { /* private window */ }
  }, [split]);

  // A new table (other dates, schools or rule) starts over. A school that needs handling is pinned to
  // "דורשים התייחסות" ("todo") until its "אישור"; one that gets a new problem goes there by itself.
  const rowKey = rows.map(r => r.school_id).join(",");
  const placedMap = placed.key === rowKey ? placed.map : {};
  useEffect(() => {
    const add = {};
    for (const r of rows) {
      const now = schoolZone(r, answers, excludedIds, flags, zoneCtx);
      if (!isSettled(now) && placedMap[r.school_id] !== "todo") add[r.school_id] = "todo";
      else if (now === "ok" && placedMap[r.school_id] === undefined && softOpen(r).length) add[r.school_id] = "todo";
    }
    if (Object.keys(add).length || placed.key !== rowKey) setPlaced({ key: rowKey, map: { ...placedMap, ...add } });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, answers, excludedIds, flags]);
  function softOpen(r) { return clarifyItems(r, answers).filter(i => i.open && i.soft); }
  // "אישור" (row, ⋯ menu, "אישור לכל המוכנים"): a school with a soft question asks first.
  function requestConfirm(ids) {
    const byIdNow = new Map(rows.map(r => [r.school_id, r]));
    if (ids.some(id => byIdNow.get(id) && softOpen(byIdNow.get(id)).length)) setConfirmFor(ids);
    else confirmIds(ids);
  }
  function confirmIds(ids) {
    const byIdNow = new Map(rows.map(r => [r.school_id, r]));
    const zeros = ids.filter(id => byIdNow.get(id) && zeroish(byIdNow.get(id)));
    if (zeros.length) setZeroOk?.(prev => ({ ...prev, ...Object.fromEntries(zeros.map(id => [id, true])) }));
    unflag(ids);
    place(ids, "ok");
  }
  // "לבקש ממנו בכל זאת" (the "לא צריכים פגישה" window): back to "דורשים התייחסות" to type a number.
  function askAnyway(r) {
    setZeroOk?.(prev => ({ ...prev, [r.school_id]: false }));
    flagRow(r.school_id, "לבקש פגישה למרות שאין לו פגישה בתאריכי הסבב");
  }
  function areaOf(r) {
    const now = zoneOf(r);
    if (isNoneZone(now)) return "none";
    return placedMap[r.school_id] === "todo" || now !== "ok" ? "todo" : "ok";
  }
  function place(ids, area) {
    setPlaced(prev => {
      const map = { ...(prev.key === rowKey ? prev.map : {}) };
      for (const id of ids) map[id] = area;
      return { key: rowKey, map };
    });
  }
  function unflag(ids) {
    if (!ids.some(id => flags[id] !== undefined)) return;
    setFlags?.(prev => {
      const next = { ...prev };
      for (const id of ids) delete next[id];
      return next;
    });
  }
  function confirmRow(r) { requestConfirm([r.school_id]); }
  function flagRow(sid, reason) {
    setFlags?.(prev => ({ ...prev, [sid]: reason.trim() }));
    place([sid], "todo");
  }
  function excludeRow(sid) {
    unflag([sid]);
    toggleExcluded([sid], true);
  }

  const areas = { ok: [], todo: [], none: [] };
  for (const r of rows) areas[areaOf(r)].push(r);
  // A row keeps its place while it is being edited: the order (by the kind of problem) is fixed when
  // a row first enters the area — a number typed in never re-sorts it; a newcomer joins at the end.
  if (orderRef.current.key !== rowKey) orderRef.current = { key: rowKey, rank: {}, next: 0 };
  const ranks = orderRef.current.rank;
  for (const r of areas.todo.filter(r => ranks[r.school_id] === undefined)
    .sort((a, b) => ZONE_ORDER.indexOf(zoneOf(a)) - ZONE_ORDER.indexOf(zoneOf(b)))) {
    ranks[r.school_id] = orderRef.current.next++;
  }
  areas.todo.sort((a, b) => ranks[a.school_id] - ranks[b.school_id]);
  const todoCount = areas.todo.length;
  // "הבא" waits until "דורשים התייחסות" is empty (RoundSetupScreen).
  // Also counts a school that is ready but not yet confirmed; 0 once the step is closed.
  useEffect(() => {
    onTodoCount?.(todoCount);
    return () => onTodoCount?.(0);
  }, [todoCount, onTodoCount]);

  function setCell(row, part, month, value) {
    const base = partMonths(row, part, answers) || {};
    const n = value === "" ? 0 : Math.max(0, Math.min(9, Math.round(Number(value) || 0)));
    setPart(row.school_id, part, { months: { ...base, [month]: n }, planned_in: undefined });
  }
  function togglePhysical(row, part, month) {
    const list = partPhysical(row, part, answers);
    const physical = list.includes(month) ? list.filter(m => m !== month) : [...list, month];
    // a new mark = one meeting; a combined meeting's two parts always together
    setAnswers(prev => withPatch(prev, row, part, physicalPatch(row, part, answers, physical, { [month]: 1 })));
  }
  // The counter next to 🏫: how many of the month's meetings are in person; 0 removes the mark.
  function setPhysicalCount(row, part, month, k) {
    if (k <= 0) return togglePhysical(row, part, month);
    setAnswers(prev => withPatch(prev, row, part, physicalPatch(row, part, answers, partPhysical(row, part, answers), { [month]: k })));
  }
  // A combined גפן+שוטף meeting's numbers in a month: shared = combined meetings, gefen / current =
  // each part's meetings on its own. Written back as each part's own number (shared + its extra).
  function setCombined(row, month, change) {
    const now = combinedCounts(row, month);
    const clamp = n => Math.max(0, Math.min(9, Math.round(Number(n) || 0)));
    const shared = clamp(change.shared ?? now.shared);
    const totals = { gefen: shared + clamp(change.gefen ?? now.gefen), current: shared + clamp(change.current ?? now.current) };
    setAnswers(prev => {
      let next = prev;
      for (const part of ["gefen", "current"]) {
        const base = partMonths(row, part, next) || {};
        next = { ...next, [row.school_id]: { ...(next[row.school_id] || {}),
          [part]: { ...(next[row.school_id]?.[part] || {}), months: { ...base, [month]: totals[part] }, planned_in: undefined } } };
      }
      return next;
    });
  }
  function combinedCounts(row, month) {
    const g = Number(partMonths(row, "gefen", answers)?.[month] || 0);
    const c = Number(partMonths(row, "current", answers)?.[month] || 0);
    return { shared: Math.min(g, c), gefen: g - Math.min(g, c), current: c - Math.min(g, c), total: Math.max(g, c) };
  }
  function setPart(sid, part, patch) {
    setAnswers(prev => ({ ...prev, [sid]: { ...(prev[sid] || {}), [part]: { ...(prev[sid]?.[part] || {}), ...patch } } }));
  }
  function setOfferAll(offer) {
    setAnswers(prev => {
      const next = { ...prev };
      for (const r of active) {
        for (const [part, p] of Object.entries(r.parts)) {
          if (p.carried > 0) next[r.school_id] = { ...(next[r.school_id] || {}), [part]: { ...(next[r.school_id]?.[part] || {}), offer } };
        }
      }
      return next;
    });
  }
  function toggleExcluded(ids, exclude) {
    setExcludedIds(prev => {
      const next = new Set(prev);
      for (const id of ids) exclude ? next.add(id) : next.delete(id);
      return next;
    });
  }

  // "לפי ההקצאה": the card's yearly allocation spread over the year (like the plan editor's
  // button), month by month of the round. Only a suggestion until "לאשר את ההצעות".
  // Says what happened — a click that changes nothing visible must still answer.
  function suggestFromAllocation() {
    const out = {};
    const without = [];
    for (const r of active) {
      for (const part of missingParts(r, answers)) {
        const allocation = Number(r.allocations?.[part] ?? r.parts[part].allocation);
        if (!(allocation > 0)) { without.push(`${r.school_name} (${PLAN_PART_LABELS[part]})`); continue; }
        const spread = spreadPlan(allocation);
        out[r.school_id] = { ...(out[r.school_id] || {}), [part]: Object.fromEntries(months.map(x => [x.month, spread[x.month] || 0])) };
      }
    }
    setSuggestions(out);
    const made = Object.values(out).reduce((n, parts) => n + Object.keys(parts).length, 0);
    setSuggestNote(made
      ? `הוצעו מספרים ל־${made} ${made === 1 ? "שורה" : "שורות"} — הם מופיעים בכחול בתאים. בדקו, ולחצו "לאשר את ההצעות".${without.length ? ` אין הקצאה שנתית בכרטיס, ולכן אין הצעה: ${without.join(", ")}.` : ""}`
      : `אין מה להציע: לבתי הספר שחסר להם מספר אין הקצאה שנתית בכרטיס (${without.join(", ")}). כתבו מספר בטבלה, או הגדירו הקצאה או תוכנית בכרטיס.`);
  }
  // Only for parts that still have no number (a plan saved meanwhile wins).
  const suggestionCount = active.reduce((s, r) => s + missingParts(r, answers).filter(part => suggestions[r.school_id]?.[part] !== undefined).length, 0);
  function applySuggestions() {
    setAnswers(prev => {
      const next = { ...prev };
      for (const r of active) {
        for (const part of missingParts(r, prev)) {
          const n = suggestions[r.school_id]?.[part];
          if (n === undefined) continue;
          next[r.school_id] = { ...(next[r.school_id] || {}), [part]: { ...(next[r.school_id]?.[part] || {}), months: n, planned_in: undefined } };
        }
      }
      return next;
    });
    setSuggestions({});
    setSuggestNote("");
  }

  // "תוכנית העבודה בכרטיס" edits the card for the whole year: every type of the card's service type,
  // not only those this round asks.
  function cardPlanTypes(row) {
    return PLAN_TYPES.filter(t => row.parts[t] || (row.card_parts || []).includes(t));
  }
  async function openPlan(row) {
    setPlanError("");
    setRowError("");
    try {
      const r = await axios.get(`/schools/${row.school_id}/year-admin-data`, { params: { academic_year: academicYear } });
      const y = r.data || {};
      // The card's contacts — names on the "משתתפים קבועים" chips; the window works without them.
      let school = null;
      try { school = (await axios.get(`/schools/${row.school_id}`)).data || null; } catch { /* names only */ }
      setPlanEdit({ row, school, plan: y.meeting_plan || null,
        inheritedParticipants: y.meeting_participants_effective || null, inheritedFromYear: y.meeting_participants_from_year || null, allocations: {
        gefen: y.meeting_allocation_gefen, current: y.meeting_allocation_current, district: y.meeting_allocation_district,
      } });
    } catch {
      setRowError(`לא הצלחנו לפתוח את תוכנית העבודה של ${row.school_name}. נסו שוב.`);
    }
  }
  // Saved to the card (like every other plan editor), then only this school is loaded again; what
  // was typed for this round is dropped so the card's plan applies.
  async function savePlan(plan) {
    const { row } = planEdit;
    setPlanSaving(true);
    setPlanError("");
    try {
      await axios.put(`/schools/${row.school_id}/year-admin-data`, { meeting_plan: plan },
        { params: { academic_year: academicYear }, headers: { "X-Client-Surface": "round_setup" } });
    } catch {
      setPlanError("השמירה נכשלה. נסו שוב.");
      setPlanSaving(false);
      return;
    }
    setPlanSaving(false);
    setPlanEdit(null);
    try {
      await onSchoolChanged(row.school_id, PLAN_TYPES);
    } catch {
      setRowError(`התוכנית נשמרה בכרטיס, אבל טעינת ${row.school_name} מחדש נכשלה. לחצו על "לנסות שוב" למעלה.`);
    }
  }
  async function meetingChanged(sid) {
    try { await onSchoolChanged(sid, []); } catch { setRowError("טעינת בית הספר מחדש נכשלה."); }
  }

  if (loading && !rows.length) return <div role="status" aria-label="טוען את תוכניות העבודה" className="text-sm text-slate-500 py-6 text-center">טוען את תוכניות העבודה של בתי הספר...</div>;
  if (error) return <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{error} <button type="button" onClick={onRetry} className="underline font-medium">לנסות שוב</button></p>;

  const q = query.trim();
  const byId = new Map(rows.map(r => [r.school_id, r]));
  const matches = r => !q || `${r.school_name} ${r.symbol || ""} ${r.city || ""} ${r.authority || ""}`.includes(q);

  // --- the tables' columns, header filters and sort --------------------------------------------
  const allCols = planColumns(partCols);
  const isShownCol = (area, c) => c.always || (shownCols[area]?.[c.key] ?? !c.hidden);
  const shownOf = area => allCols.filter(c => isShownCol(area, c));
  const metaOf = area => [...allCols, ...(area === "todo" ? [PROBLEMS_COL] : [])];
  const userName = Object.fromEntries((orgUsers || []).map(u => [u.id, u.full_name || u.email || ""]));
  // A part's advisors: the card's, or those chosen for a type added to this round only.
  function advisorIds(r, part) {
    const added = partAdditions[r.school_id]?.[part]?.advisor_ids;
    return (r.card_defaults?.[part]?.advisor_ids?.length ? r.card_defaults[part].advisor_ids : added) || [];
  }
  const advisorNames = (r, part) => advisorIds(r, part).map(id => userName[id]).filter(Boolean);
  function advisorCell(r, part) {
    const names = advisorNames(r, part);
    if (!names.length) return <span className="text-slate-400">—</span>;
    const self = (r.separate_parts?.[part] || []).length > 0;
    return <>{names.join(", ")}{self && <span className="block text-xs text-slate-600">(קובע לעצמו)</span>}</>;
  }
  const PROBLEM_TAGS = { noplan: "חסר מספר פגישות", clarify: "שאלה פתוחה", zero: "אין פגישה בתקופת הסבב", check: "כדאי לבדוק", flagged: "הועבר ידנית" };
  // What a plain column shows (and filters by).
  const cellText = (r, key) => (key === "service" ? MEETING_SERVICE_TYPE_LABELS[r.card_service_type] || "לא הוגדר"
    : key === "name" ? r.school_name || "" : r[key] || "");
  function filterValuesOf(r) {
    const zone = zoneOf(r);
    const fv = {
      name: cellText(r, "name"), symbol: cellText(r, "symbol"), city: cellText(r, "city"), authority: cellText(r, "authority"),
      district: cellText(r, "district"), service: cellText(r, "service"),
      problems: [PROBLEM_TAGS[zone] || (readyOf(r) ? "מוכן לאישור" : null), ...(softOpen(r).length ? ["שאלה פתוחה"] : [])].filter(Boolean),
    };
    for (const part of partCols) fv[`advisor_${part}`] = advisorNames(r, part);
    return fv;
  }
  // A filter on a column the table no longer has (e.g. a meeting type that left it) is ignored.
  const liveFilters = area => Object.fromEntries(Object.entries(tableState[area].filters).filter(([k]) => metaOf(area).some(c => c.key === k)));
  function areaRows(area) {
    const st = { ...tableState[area], filters: liveFilters(area) };
    const base = areas[area].filter(matches).map(r => ({ r, filterValues: filterValuesOf(r) }));
    let out = base.filter(x => passesAllColumnFilters(x, st.filters, metaOf(area)));
    if (st.sort.length) out = [...out].sort(buildRowComparator(st.sort, metaOf(area)));
    return { base, list: out.map(x => x.r) };
  }
  const shown = { ok: areaRows("ok"), todo: areaRows("todo") };
  // "סינונים פעילים · מוצגים X מתוך Y" over a filtered table (like the home screen).
  function filterBar(area) {
    const st = { ...tableState[area], filters: liveFilters(area) };
    const keys = Object.keys(st.filters);
    if (!keys.length) return null;
    const setFilters = f => setTableState(prev => ({ ...prev, [area]: { ...prev[area], filters: f } }));
    const meta = metaOf(area);
    return (
      <div role="group" aria-label={`סינונים פעילים בטבלת ${area === "ok" ? "תקינים" : "דורשים התייחסות"}`}
        className="flex flex-wrap items-center gap-2 px-3 py-2 bg-blue-50 border-b border-blue-100 text-sm">
        <span className="font-medium text-blue-800">סינונים פעילים · מוצגים {shown[area].list.length} מתוך {areas[area].length}:</span>
        {keys.map(key => {
          const c = meta.find(x => x.key === key);
          const values = [...new Set(shown[area].base.flatMap(x => [].concat(x.filterValues[key] ?? [])))];
          const summary = describeColumnFilter(st.filters[key], c?.fmt, values);
          const hidden = c && !c.always && !isShownCol(area, c);
          return (
            <span key={key} className="inline-flex items-center gap-1 pl-1 pr-2.5 py-0.5 rounded-full bg-white border border-blue-200 text-blue-800">
              <span><span className="font-medium">{c?.label || key}</span>{summary && `: ${summary}`}{hidden && <span className="text-blue-500"> (עמודה מוסתרת)</span>}</span>
              <button type="button" onClick={() => { const next = { ...st.filters }; delete next[key]; setFilters(next); }}
                className="w-5 h-5 rounded-full hover:bg-blue-100 leading-none" aria-label={`הסר סינון: ${c?.label || key}`}>✕</button>
            </span>
          );
        })}
        <button type="button" onClick={() => setFilters({})} className="mr-auto text-blue-700 underline hover:text-blue-900">נקה סינון</button>
      </div>
    );
  }
  const carriedOpen = active.some(r => Object.values(r.parts).some(p => p.carried > 0));

  function questionText(item, row) {
    const p = row.parts[item.part];
    const type = PLAN_PART_LABELS[item.part];
    if (item.kind === "carried") return `לפי תוכנית העבודה, עד תחילת הסבב היו צריכות להיות ${p.planned_before} פגישות ${type}, ונספרו ${p.held?.counted ?? 0}. חסרות ${p.carried}. לבקש אותן בסבב הזה?`;
    if (item.kind === "ahead") return `לפני הסבב נספרו ${p.held?.counted ?? 0} פגישות ${type}, יותר ממה שתוכנן עד עכשיו (${p.planned_before}). להוריד ${p.ahead} מהסבב?`;
    const m = item.q;
    const when = <bdi>{formatDateDMY(m.date)}</bdi>;
    if (m.reason === "length") return <>בפגישת {type} מ־{when} נרשמו {m.planned} דקות, אבל נמדדו רק {m.actual}. לספור אותה כפגישה?</>;
    if (m.status === "scheduled") return <>פגישת {type} מ־{when} עדיין רשומה "נקבעה", למרות שהתאריך עבר. היא התקיימה?</>;
    return <>פגישת {type} מ־{when} רשומה "{STATUS_LABELS[m.status] || m.status}". לספור אותה כאילו התקיימה?</>;
  }

  function openQuestions(row) {
    const ids = clarifyItems(row, answers).filter(i => i.kind === "meeting").map(i => i.q.id);
    setQuestionsFor({ sid: row.school_id, ids });
  }

  // One question with its answers (the questions window, and under its meeting in "פגישות השנה").
  function questionBox(item, row) {
    const options = answersOf(item, row);
    return (
      <div className={`rounded-lg border px-3 py-2 ${item.open ? "border-amber-300 bg-amber-50" : "border-slate-200 bg-slate-50"}`}>
        <p className="text-slate-800">{questionText(item, row)}</p>
        <div className="flex flex-wrap gap-3 mt-1.5">
          {options.map(([label, result, onClick, pressed]) => (
            <div key={label} className="flex flex-col items-start gap-0.5 max-w-xs">
              <button type="button" aria-pressed={pressed} onClick={onClick}
                className={`px-2.5 py-1 rounded-md border ${pressed ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-slate-400 bg-white hover:bg-slate-50"}`}>{label}</button>
              <span className="text-xs text-slate-700">{result}</span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  // [label, what happens, onClick, pressed] per answer. Every question must be answered: a school
  // with an open question stays in "דורשים התייחסות", and "הבא" waits for it.
  function answersOf(item, row) {
    const sid = row.school_id, p = row.parts[item.part];
    const a = answers[sid]?.[item.part] || {};
    if (item.kind === "carried") return [
      ["כן, לבקש בסבב", `יתווספו ${p.carried} לסבב.`, () => setPart(sid, item.part, { offer: true }), a.offer === true],
      ["לא עכשיו", "לא יתווספו. הן יופיעו שוב בסבב הבא.", () => setPart(sid, item.part, { offer: false }), a.offer === false],
    ];
    if (item.kind === "ahead") {
      const { plannedIn } = partAnswer(row, item.part, answers);
      const lower = () => {
        const next = { ...(p.months || {}) };
        let left = p.ahead;
        for (const { month } of [...months].reverse()) {
          const take = Math.min(left, next[month] || 0);
          next[month] = (next[month] || 0) - take;
          left -= take;
        }
        setPart(sid, item.part, { months: next, planned_in: undefined, ahead_seen: true });
      };
      return [
        ["כן, להוריד", `בסבב יבוקשו ${Math.max(0, Number(p.planned_in || 0) - p.ahead)} במקום ${p.planned_in} (מהחודשים האחרונים).`,
          lower, a.ahead_seen && Number(plannedIn) !== Number(p.planned_in)],
        ["להשאיר", `בסבב יבוקשו ${p.planned_in}, כמו בתוכנית.`,
          () => setPart(sid, item.part, { months: undefined, planned_in: undefined, ahead_seen: true }), a.ahead_seen && Number(plannedIn) === Number(p.planned_in)],
      ];
    }
    const inRound = item.q.date >= startDate;
    const yes = item.q.reason === "length" ? "כן, לספור" : item.q.status === "scheduled" ? "כן, התקיימה" : "כן, לספור";
    const no = item.q.reason === "length" ? "לא לספור" : item.q.status === "scheduled" ? "לא התקיימה" : "לא לספור";
    return [
      [yes, inRound ? "נחשבת לפגישה של הסבב, ולא תתבקש פגישה במקומה." : "נחשבת לפגישה שכבר התקיימה לפני הסבב.",
        () => onDecide?.(item.q.id, true, sid), false],
      [no, inRound ? "בית הספר יתבקש לקבוע פגישה במקומה." : "לא נחשבת. אם בגללה חסרות פגישות, תישאלו אם לבקש אותן.",
        () => onDecide?.(item.q.id, false, sid), false],
    ];
  }

  const monthEdge = part => (part === partCols[partCols.length - 1] ? "border-l-slate-300!" : "");
  // One month + type: the number of meetings, editable for this round only.
  function monthCell(row, part, month) {
    const p = row.parts[part];
    const key = `${part}-${month}`;
    if (!p) {
      // A card type the round doesn't ask because its advisor books it on their own (step "יועצים").
      const separate = (row.separate_parts?.[part] || []).filter(Boolean);
      if (separate.length) {
        const text = `ייקבע מול ${separate.map(name => name.trim().split(/\s+/)[0]).join(", ")}`; // first names; full names in the tooltip
        return (
          <td key={key} className={`px-1 py-2 align-top text-center text-xs text-slate-600 ${monthEdge(part)}`}
            title={`${separate.join(", ")} קובע/ת את פגישות ה${PLAN_PART_LABELS[part]} בעצמו/ה (שלב "יועצים"), לכן הסבב לא מבקש אותן מבית הספר.`}>{text}</td>
        );
      }
      if (canAddParts && onPartAddition) {
        // The card doesn't have this type: "אין צורך", or add it to this round only — from any month's
        // cell (it adds the type to the whole round; that month's cell then gets the focus).
        return (
          <td key={key} className={`px-1 py-2 align-top text-center text-xs text-slate-500 ${monthEdge(part)}`}>
            אין צורך
            <button type="button" onClick={() => setAddPartFor({ row, part, month })}
              aria-label={`הוסף בכל זאת פגישות ${PLAN_PART_LABELS[part]} ל${row.school_name} בסבב הזה (מ${MONTH_NAMES[month]})`}
              className="block mx-auto mt-0.5 text-[11px] text-blue-700 underline whitespace-nowrap">הוסף בכל זאת</button>
          </td>
        );
      }
      return <td key={key} className={`px-1 py-2 text-center text-slate-400 ${monthEdge(part)}`}><span aria-hidden="true">—</span><span className="sr-only">לא נדרש</span></td>;
    }
    const pm = partMonths(row, part, answers);
    const value = pm ? (pm[month] ?? 0) : "";
    const suggested = !pm ? suggestions[row.school_id]?.[part]?.[month] : undefined;
    const changed = p.has_card_plan && pm && Number(pm[month] || 0) !== Number(p.card_months?.[month] || 0);
    const missing = pm === null;
    const label = `${row.school_name} — פגישות ${PLAN_PART_LABELS[part]} ב${MONTH_NAMES[month]}`;
    // The number sits in the cell itself, with no box of its own; the cell shows its state:
    // a red ✕ = a number is missing (hidden while typing), dashed blue = a suggestion, blue = changed for this round.
    const state = suggested !== undefined ? "outline-2 outline-dashed -outline-offset-2 outline-blue-500 bg-blue-50"
      : changed ? "bg-blue-50" : "";
    const missingTip = "לחצו כדי לעדכן את מספר הפגישות לתקופה זו.";
    return (
      <td key={key} className={`px-1 py-2 align-top text-center ${monthEdge(part)} ${state}`}>
        <label htmlFor={`plan-${row.school_id}-${key}`} className="sr-only">{label}</label>
        <span className="relative inline-block">
        <input id={`plan-${row.school_id}-${key}`} type="number" min="0" max="9" inputMode="numeric"
          value={value} placeholder={suggested !== undefined ? String(suggested) : ""}
          onChange={e => setCell(row, part, month, e.target.value)}
          title={missing && suggested === undefined ? missingTip : changed ? `בכרטיס: ${p.card_months?.[month] || 0} · לסבב הזה בלבד` : undefined}
          aria-invalid={missing || undefined}
          className={`w-11 text-center bg-transparent rounded py-0.5 font-medium text-slate-900 focus:outline-2 focus:outline-blue-600 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none ${missing ? "cursor-pointer focus:cursor-text" : ""} peer ${suggested !== undefined ? "placeholder:text-blue-700 placeholder:font-semibold" : ""}`} />
        {missing && suggested === undefined && (
          <span aria-hidden="true" className={`pointer-events-none absolute inset-0 flex items-center justify-center text-red-500 font-bold peer-focus:hidden ${attempted ? "text-base" : "text-sm"}`}>✕</span>
        )}
        </span>
        {Number(value) > 0 && (() => {
          const on = partPhysical(row, part, answers).includes(month);
          const n = Number(value);
          const k = on ? partPhysicalCounts(row, part, answers)[month] : 0;
          const many = on && n > 1;
          const what = !on ? "פגישה מרחוק" : n === 1 ? "פגישה פיזית" : k === n ? "כל הפגישות פיזיות" : `${k} פיזיות מתוך ${n}`;
          const step = "w-5 h-5 rounded border border-amber-400 text-xs leading-none text-amber-900 hover:bg-amber-100 disabled:opacity-30 disabled:hover:bg-transparent";
          return (
            <>
              <span className="flex items-center justify-center gap-0.5 mt-0.5">
                {many && (
                  <button type="button" onClick={() => setPhysicalCount(row, part, month, k - 1)} className={step}
                    aria-label={`${label}: פחות פגישות פיזיות${k === 1 ? " (יבטל את הסימון הפיזי)" : ""}`}>−</button>
                )}
                <button type="button" aria-pressed={on} onClick={() => togglePhysical(row, part, month)}
                  aria-label={`${label}: ${what}. לחצו כדי להפוך ${on ? "למרחוק" : "לפיזית"}`}
                  title={on ? "פיזית: היועץ מגיע לבית הספר. לחצו כדי להפוך למרחוק." : "מרחוק. לחצו כדי להפוך לפיזית."}
                  className={`w-6 h-6 rounded-full border text-xs leading-none ${on ? "bg-amber-100 border-amber-400" : "border-slate-200 grayscale opacity-40 hover:opacity-100"}`}>
                  <span aria-hidden="true">🏫</span>
                </button>
                {many && (
                  <>
                    <span className="text-xs font-semibold text-amber-900 min-w-[0.75rem]" aria-hidden="true">{k}</span>
                    <button type="button" onClick={() => setPhysicalCount(row, part, month, k + 1)} disabled={k >= n} className={step}
                      aria-label={`${label}: עוד פגישה פיזית`}>+</button>
                  </>
                )}
              </span>
              {many && (
                <span className="block text-[11px] text-slate-600 whitespace-nowrap">
                  {k === n ? "כולן פיזיות" : `${k} פיזית · ${n - k} מרחוק`}
                </span>
              )}
            </>
          );
        })()}
        {changed && <span className="block text-xs text-blue-700 whitespace-nowrap">בכרטיס: {p.card_months?.[month] || 0}</span>}
      </td>
    );
  }

  // A combined גפן+שוטף meeting as one cell over its two columns — only when both parts have their
  // numbers per month and the columns sit side by side (else the two cells, as before).
  function combinedShown(row) {
    const gi = partCols.indexOf("gefen");
    return combinedRow(row) && gi >= 0 && partCols[gi + 1] === "current"
      && !!partMonths(row, "gefen", answers) && !!partMonths(row, "current", answers);
  }
  function combinedCell(row, month) {
    const key = `gefen_current-${month}`;
    const { shared, gefen, current, total } = combinedCounts(row, month);
    const pg = row.parts.gefen, pc = row.parts.current;
    const cardG = Number(pg.card_months?.[month] || 0), cardC = Number(pc.card_months?.[month] || 0);
    const changed = (pg.has_card_plan || pc.has_card_plan) && (cardG !== shared + gefen || cardC !== shared + current || cardG !== cardC);
    const label = `${row.school_name} — פגישות גפן+שוטף משותפות ב${MONTH_NAMES[month]}`;
    const extraOpen = gefen > 0 || current > 0 || extrasFor === `${row.school_id}-${month}`;
    const on = total > 0 && partPhysical(row, "gefen", answers).includes(month);
    const k = on ? partPhysicalCounts(row, "gefen", answers)[month] || 1 : 0;
    const step = "w-5 h-5 rounded border border-amber-400 text-xs leading-none text-amber-900 hover:bg-amber-100 disabled:opacity-30 disabled:hover:bg-transparent";
    const small = "w-5 h-5 rounded border border-slate-300 text-xs leading-none text-slate-700 hover:bg-slate-100 disabled:opacity-30";
    return (
      <td key={key} colSpan={2} className={`px-1 py-2 align-top text-center ${monthEdge("current")} ${changed ? "bg-blue-50" : ""}`}>
        <span className="block text-[11px] text-slate-600 whitespace-nowrap">פגישה משותפת</span>
        <label htmlFor={`plan-${row.school_id}-${key}`} className="sr-only">{label}</label>
        <input id={`plan-${row.school_id}-${key}`} type="number" min="0" max="9" inputMode="numeric" value={shared}
          onChange={e => setCombined(row, month, { shared: e.target.value })}
          title="פגישה אחת לגפן ולשוטף יחד"
          className="w-11 text-center bg-transparent rounded py-0.5 font-medium text-slate-900 focus:outline-2 focus:outline-blue-600 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none" />
        {extraOpen ? [["gefen", gefen], ["current", current]].map(([part, n]) => (
          <span key={part} className="flex items-center justify-center gap-1 mt-0.5 text-[11px] text-slate-700 whitespace-nowrap">
            + {PLAN_PART_LABELS[part]} בלבד:
            <button type="button" className={small} disabled={n <= 0} onClick={() => setCombined(row, month, { [part]: n - 1 })}
              aria-label={`${row.school_name} — פחות פגישות ${PLAN_PART_LABELS[part]} בלבד ב${MONTH_NAMES[month]}`}>−</button>
            <span className="font-semibold min-w-[0.75rem]">{n}</span>
            <button type="button" className={small} disabled={n >= 9} onClick={() => setCombined(row, month, { [part]: n + 1 })}
              aria-label={`${row.school_name} — עוד פגישת ${PLAN_PART_LABELS[part]} בלבד ב${MONTH_NAMES[month]}`}>+</button>
          </span>
        )) : (
          <button type="button" onClick={() => setExtrasFor(`${row.school_id}-${month}`)}
            className="block mx-auto mt-0.5 text-[11px] text-blue-700 underline whitespace-nowrap"
            aria-label={`${row.school_name}: הוספת פגישת גפן או שוטף נפרדת ב${MONTH_NAMES[month]}`}>+ פגישה נפרדת</button>
        )}
        {total > 0 && (
          <span className="flex items-center justify-center gap-0.5 mt-0.5">
            {on && total > 1 && (
              <button type="button" onClick={() => setPhysicalCount(row, "gefen", month, k - 1)} className={step}
                aria-label={`${label}: פחות פגישות פיזיות${k === 1 ? " (יבטל את הסימון הפיזי)" : ""}`}>−</button>
            )}
            <button type="button" aria-pressed={on} onClick={() => togglePhysical(row, "gefen", month)}
              aria-label={`${label}: ${on ? (total === 1 ? "פגישה פיזית" : `${k} פיזיות מתוך ${total}`) : "פגישה מרחוק"}. לחצו כדי להפוך ${on ? "למרחוק" : "לפיזית"}`}
              title={on ? "פיזית: היועץ מגיע לבית הספר. לחצו כדי להפוך למרחוק." : "מרחוק. לחצו כדי להפוך לפיזית."}
              className={`w-6 h-6 rounded-full border text-xs leading-none ${on ? "bg-amber-100 border-amber-400" : "border-slate-200 grayscale opacity-40 hover:opacity-100"}`}>
              <span aria-hidden="true">🏫</span>
            </button>
            {on && total > 1 && (
              <>
                <span className="text-xs font-semibold text-amber-900 min-w-[0.75rem]" aria-hidden="true">{k}</span>
                <button type="button" onClick={() => setPhysicalCount(row, "gefen", month, k + 1)} disabled={k >= total} className={step}
                  aria-label={`${label}: עוד פגישה פיזית`}>+</button>
              </>
            )}
          </span>
        )}
        {changed && <span className="block text-xs text-blue-700 whitespace-nowrap">בכרטיס: גפן {cardG} · שוטף {cardC}</span>}
      </td>
    );
  }

  // Under the school's name: what isn't per month (a total from before the months, missed meetings).
  function rowNotes(row) {
    const notes = [];
    for (const part of Object.keys(row.parts)) {
      const p = row.parts[part];
      const { plannedIn, offer, months: pm } = partAnswer(row, part, answers);
      const label = PLAN_PART_LABELS[part];
      if (!pm && plannedIn !== null && plannedIn !== undefined && plannedIn !== "") notes.push(`${label}: ${plannedIn} בכל תאריכי הסבב (בלי חלוקה לחודשים)`);
      if (offer && p.carried > 0) notes.push(`${label}: עוד ${p.carried} שחסרו מלפני הסבב, בכל תאריכי הסבב`);
    }
    return notes;
  }

  // "הקצאת פגישות" (the ⋯ menu): per meeting type, the year's allocation against what was counted
  // before the round + what the round asks + what is booked after it. left < 0 = over the allocation.
  function allocationLines(row) {
    return ORDERED_PARTS.filter(part => row.parts[part] || (row.card_parts || []).includes(part)).map(part => {
      const p = row.parts[part];
      if (!p) return { part, requested: false };
      const allocation = Number(row.allocations?.[part] ?? p.allocation);
      const held = p.held?.counted || 0;
      const inRound = partTotal(row, part, answers);
      const after = p.after_round || 0;
      const left = allocation > 0 && inRound != null ? allocation - held - inRound - after : null;
      return { part, requested: true, allocation, held, inRound, after, left };
    });
  }


  // What a "בעיות" line says about one open question — the full question is in the questions window.
  function problemLabel(item, row) {
    const p = row.parts[item.part];
    const type = PLAN_PART_LABELS[item.part];
    if (item.kind === "carried") return `חסרות ${p.carried} פגישות ${type} מלפני הסבב — לבקש אותן?`;
    if (item.kind === "ahead") return `נספרו יותר פגישות ${type} מהתוכנית — להוריד ${p.ahead}?`;
    const m = item.q;
    const when = formatDateDMY(m.date);
    if (m.reason === "length") return `פגישת ${type} מ־${when} נמדדה קצרה — לספור אותה?`;
    if (m.status === "scheduled") return `פגישת ${type} מ־${when} עדיין "נקבעה" — היא בוצעה?`;
    return `פגישת ${type} מ־${when} "${STATUS_LABELS[m.status] || m.status}" — לספור אותה?`;
  }

  function schoolRow(r, area) {
    const todo = area === "todo";
    const zone = zoneOf(r);
    const zero = zone === "zero" || zone === "check";
    const ready = todo && (readyOf(r) || zero); // everything handled — waits for its "אישור"
    const mismatch = allocationMismatch(r);
    const flagged = flags[r.school_id] !== undefined;
    const items = clarifyItems(r, answers);
    const openItems = items.filter(i => i.open);
    const hasSoft = openItems.some(i => i.soft);
    const missing = missingParts(r, answers);
    const planParts = cardPlanTypes(r);
    const over = allocationLines(r).some(l => l.left !== null && l.left < 0);
    const menu = [
      ...(planParts.length ? [["תוכנית העבודה בכרטיס", () => openPlan(r)]] : []),
      ["הקצאת פגישות", () => setAllocationFor(r.school_id)],
      ["פגישות השנה", () => setMeetingsFor(r)],
      ...(items.length ? [[openItems.length ? `שאלות (${items.length})` : `שאלות שנענו (${items.length})`, () => openQuestions(r)]] : []),
      ["פתיחת כרטיס בית הספר (בלשונית חדשה)", () => window.open(`/school/${r.school_id}`, "_blank", "noopener")],
      ...(!todo ? [["העבר ל\"דורשים התייחסות\"", () => { setFlagReason(""); setFlagFor(r.school_id); }]] : []),
      ...(ready ? [["העבר ל\"תקינים\"", () => confirmRow(r)]] : []),
      ["החרג בית ספר מהסבב", () => setExcludeFor(r.school_id), true],
    ];
    return (
      <tr key={r.school_id} className={ready ? "bg-emerald-50/70" : "hover:bg-slate-50/80"}>
        <th scope="row" className="text-right font-normal align-top px-2 py-2 min-w-[9rem]">
          <span className="text-slate-800 font-medium">{r.school_name}</span>
          {overlapIds.has(r.school_id) && <span className="mr-1 text-xs text-amber-700">(גם בסבב אחר)</span>}
          {over && (
            <button type="button" onClick={() => setAllocationFor(r.school_id)}
              className="block text-xs font-semibold text-amber-800 hover:underline">⚠ חריגה מההקצאה</button>
          )}
          {mismatch.length > 0 && zone !== "check" && (
            <button type="button" onClick={() => setAllocationFor(r.school_id)}
              title={mismatch.map(m => `${PLAN_PART_LABELS[m.part]}: הקצאה ${m.allocation} בשנה, בתוכנית העבודה ${m.planned}`).join(" · ")}
              className="block text-xs font-semibold text-amber-800 hover:underline">⚠ ההקצאה לא תואמת את תוכנית העבודה</button>
          )}
          {rowNotes(r).map(n => <span key={n} className="block text-xs text-slate-700">{n}</span>)}
          {Object.keys(partAdditions[r.school_id] || {}).map(part => (
            <span key={part} className="flex items-center gap-1 text-xs text-blue-800">
              {PLAN_PART_LABELS[part]}: נוסף לסבב
              {onPartAddition && (
                <button type="button" aria-label={`ביטול הוספת ${PLAN_PART_LABELS[part]} ל${r.school_name}`}
                  onClick={() => onPartAddition(r.school_id, part, null)} className="text-slate-500 hover:text-red-700">✕</button>
              )}
            </span>
          ))}
        </th>
        {shownOf(area).filter(c => !c.always).map((c, i, arr) => (
          <td key={c.key} className={`px-2 py-2 align-top text-slate-800 ${c.part ? "min-w-[6rem]" : "whitespace-nowrap"} ${i === arr.length - 1 ? "border-l-slate-300!" : ""}`}>
            {c.part ? advisorCell(r, c.part) : (cellText(r, c.key) || "—")}
          </td>
        ))}
        {months.map(x => partCols.map(part => (combinedShown(r) && part === "current" ? null
          : combinedShown(r) && part === "gefen" ? combinedCell(r, x.month) : monthCell(r, part, x.month))))}
        {todo && (
          <td className="px-2 py-2 align-top min-w-[13rem] max-w-[18rem]">
            <ul className="flex flex-col gap-1 text-slate-800 font-medium">
              {missing.length > 0 && (
                <li>חסר מספר פגישות ({missing.map(part => PLAN_PART_LABELS[part]).join(", ")}) — כתבו אותו בטבלה</li>
              )}
              {openItems.map(item => (
                <li key={item.key}>
                  <button type="button" onClick={() => openQuestions(r)}
                    className="text-right font-medium underline decoration-dotted underline-offset-2 hover:text-slate-950">{problemLabel(item, r)}</button>
                </li>
              ))}
              {zone === "check" && (
                <li className="text-amber-900">⚠ כדאי לבדוק: {mismatch.map(m => `בכרטיס הקצאה של ${m.allocation} פגישות ${PLAN_PART_LABELS[m.part]} בשנה, ובתוכנית העבודה רק ${m.planned}`).join("; ")} — ולכן אין לו פגישה בתאריכי הסבב. אם זו טעות, תקנו את תוכנית העבודה (⋯ ← תוכנית העבודה בכרטיס). אם זה בכוונה, לחצו "אישור".</li>
              )}
              {zone === "zero" && (
                <li>לפי תוכנית העבודה אין לו פגישה בתאריכי הסבב ({Object.keys(r.parts).map(part => `${PLAN_PART_LABELS[part]}: ${planMonthsText(r, part)}`).join(" · ")}). לא צריך פגישה? לחצו "אישור". צריך? כתבו מספר בטבלה.</li>
              )}
              {flagged && (
                <li>הועבר ידנית{flags[r.school_id] ? `. סיבה: ${flags[r.school_id]}` : ""}</li>
              )}
              {ready && !zero && !flagged && !hasSoft && <li role="status">✓ אין בעיות — אפשר לאשר</li>}
              {ready && flagged && <li>אין בעיה אחרת. כשהבדיקה הסתיימה, לחצו "אישור".</li>}
            </ul>
          </td>
        )}
        <td className="px-1 py-2 align-top">
          <div className="flex items-start gap-1">
            {todo && (
              <button type="button" disabled={!ready} onClick={() => confirmRow(r)}
                aria-label={ready ? `אישור: להעביר את ${r.school_name} ל"תקינים"` : `אישור: ${r.school_name} — יש עוד בעיות`}
                title={ready ? undefined : "אפשר לאשר אחרי שכל הבעיות מטופלות"}
                className={`text-sm px-3 py-1 rounded-lg font-semibold whitespace-nowrap ${ready ? "bg-emerald-600 text-white shadow-sm hover:bg-emerald-700" : "bg-slate-200 text-slate-500 cursor-not-allowed"}`}>
                אישור
              </button>
            )}
            <SchoolRowMenu row={r} items={menu} />
          </div>
        </td>
      </tr>
    );
  }

  function headCell(area, c, base, last) {
    const st = tableState[area];
    return (
      <th key={c.key} scope="col" rowSpan={2}
        className={`text-right px-2 py-2 align-bottom ${last ? "border-l-slate-300!" : ""}`}>
        <div className="inline-flex items-center gap-1 whitespace-nowrap">
          <span>{c.label}</span>
          <ColumnHeaderFilter colDef={c} columnFilters={st.filters} sortSpecs={st.sort}
            setColumnFilters={u => setTableState(prev => ({ ...prev, [area]: { ...prev[area], filters: typeof u === "function" ? u(prev[area].filters) : u } }))}
            setSortSpecs={u => setTableState(prev => ({ ...prev, [area]: { ...prev[area], sort: typeof u === "function" ? u(prev[area].sort) : u } }))}
            openKey={openFilter[area]} setOpenKey={k => setOpenFilter(prev => ({ ...prev, [area]: typeof k === "function" ? k(prev[area]) : k }))}
            baseDisplayRows={base} allFilterMeta={metaOf(area)} />
        </div>
      </th>
    );
  }
  function tableHead(area, base) {
    const todo = area === "todo";
    const cols = shownOf(area);
    return (
      <thead className="bg-slate-100 text-slate-700 sticky top-0 z-10 [&_th]:border-b-slate-300!">
        <tr>
          {cols.map((c, i) => headCell(area, c, base, i === cols.length - 1))}
          {months.map(x => (
            <th key={x.month} scope="colgroup" colSpan={partCols.length} className="px-2 pt-2 pb-1 text-center border-l-slate-300!">
              <span className="block font-bold text-slate-800">{MONTH_NAMES[x.month]}</span>
              <span className="block text-xs font-normal whitespace-nowrap"><bdi>{shortDate(x.start)}</bdi>–<bdi>{shortDate(x.end)}</bdi></span>
            </th>
          ))}
          {todo && headCell(area, PROBLEMS_COL, base, false)}
          <th scope="col" rowSpan={2} className="px-1 py-2 border-l-0! align-bottom">
            <span className="sr-only">פעולות</span>
            <ColumnsMenu area={area} cols={allCols} isShown={c => isShownCol(area, c)}
              onToggle={c => setShownCols(prev => ({ ...prev, [area]: { ...(prev[area] || {}), [c.key]: !isShownCol(area, c) } }))} />
          </th>
        </tr>
        <tr>
          {months.map(x => partCols.map((part, i) => (
            <th key={`${x.month}-${part}`} scope="col"
              className={`px-1 pb-2 text-center text-xs font-semibold ${i === partCols.length - 1 ? "border-l-slate-300!" : ""}`}>
              {PLAN_PART_LABELS[part]}
            </th>
          )))}
        </tr>
      </thead>
    );
  }

  // One area's table. "דורשים התייחסות" lists the schools with no number first, then those with a question.
  function areaTable(area, empty) {
    const { base, list } = shown[area];
    const cols = shownOf(area).length + partCols.length * Math.max(1, months.length) + 1 + (area === "todo" ? 1 : 0);
    const filtered = Object.keys(liveFilters(area)).length > 0;
    return (
      <table className="w-full text-sm bg-white border-separate border-spacing-0 [&_th]:border-b [&_td]:border-b [&_th]:border-l [&_td]:border-l [&_th]:border-slate-200 [&_td]:border-slate-200 [&_td:last-child]:border-l-0!">
        {tableHead(area, base)}
        <tbody>
          {list.slice(0, 300).map(r => schoolRow(r, area))}
          {list.length === 0 && (
            <tr><td colSpan={cols} className="px-3 py-6 text-center text-slate-500">{filtered ? "אין בתי ספר שעונים על הסינון." : q ? "אין בית ספר בשם הזה כאן." : empty}</td></tr>
          )}
          {list.length > 300 && (
            <tr><td colSpan={cols} className="px-3 py-2 text-xs text-slate-500">מוצגים 300 מתוך {list.length} — צמצמו בחיפוש. כל בתי הספר נכללים בסבב.</td></tr>
          )}
        </tbody>
      </table>
    );
  }

  // Not the hand-moved ones: each of them is checked and confirmed on its own.
  // With a filter on, they act on the schools shown only.
  const todoShown = Object.keys(liveFilters("todo")).length ? shown.todo.list : areas.todo;
  const readyIds = todoShown.filter(r => readyOf(r) && flags[r.school_id] === undefined).map(r => r.school_id);
  function confirmAllReady() { requestConfirm(readyIds); }
  // "אין פגישה בתקופת הסבב — אישור לכולם": only those whose work plan simply has no meeting then
  // (never a "כדאי לבדוק" one — each of those is looked at on its own).
  const zeroIds = todoShown.filter(r => zoneOf(r) === "zero" && flags[r.school_id] === undefined).map(r => r.school_id);
  const noplanInTodo = areas.todo.some(r => zoneOf(r) === "noplan");
  const carriedInTodo = areas.todo.some(r => Object.values(r.parts).some(p => p.carried > 0));

  // Side by side, the two areas share a grid (subgrid rows), so their headings are always the same
  // height and the tables start on the same line. In tabs (narrow screens) each is a plain column.
  const panelLayout = narrow ? "flex-1 min-w-0 min-h-0 flex flex-col" : "row-span-2 grid grid-rows-subgrid min-w-0 min-h-0";
  const headingClass = "px-4 py-3 flex flex-col items-center justify-center gap-1 text-center text-white";
  const titleClass = "text-[1.3125rem] font-bold leading-tight"; // 1.5 × the text around it

  const okPanel = (
    <section aria-labelledby="plan-area-ok" className={`${panelLayout} rounded-xl border-2 border-emerald-700 bg-white overflow-hidden`}>
      <div className={`${headingClass} bg-emerald-700`}>
        <h3 id="plan-area-ok" className={titleClass}>תקינים - {areas.ok.length}</h3>
        <p>בתי ספר עם הקצאה ברורה לפי תוכנית העבודה</p>
      </div>
      <div className="flex-1 min-h-0 flex flex-col">
        {filterBar("ok")}
        <div className="flex-1 min-h-0 overflow-auto">
          {areaTable("ok", "אין עדיין בתי ספר תקינים. כשמסיימים לטפל בבית ספר ב\"דורשים התייחסות\" ולוחצים \"אישור\", הוא עובר לכאן.")}
        </div>
      </div>
    </section>
  );

  const tools = todoCount > 0 && (noplanInTodo || (carriedInTodo && carriedOpen) || readyIds.length > 1 || zeroIds.length > 0);
  const todoPanel = (
    <section aria-labelledby="plan-area-todo" className={`${panelLayout} rounded-xl border-2 bg-white overflow-hidden ${todoCount ? "border-red-600" : "border-emerald-700"}`}>
      <div className={`${headingClass} ${todoCount ? "bg-red-600" : "bg-emerald-700"}`}>
        <h3 id="plan-area-todo" className={titleClass}>דורשים התייחסות - {todoCount}</h3>
        <p>בתי ספר שלא ניתן היה לקבוע עבורם כמה פגישות נחוצות ומאיזה סוג לתקופות המבוקשות. יש לפתור את הבעיות ולהזין את כמות הפגישות מהסוג המבוקש כדי להעביר את בית הספר לאזור התקין.</p>
      </div>
      <div className="min-h-0 flex flex-col">
        {todoCount > 0 && filterBar("todo")}
        <div className="flex-1 min-h-0 overflow-auto">
          {todoCount ? areaTable("todo", "אין כאן בתי ספר.") : (
            <p role="status" className="px-4 py-10 text-center text-emerald-800 font-medium">✓ הכול תקין — אפשר להמשיך ל"הבא".</p>
          )}
        </div>
        {tools && (
          <div className="border-t border-slate-200 bg-slate-50 px-3 py-2 flex flex-col gap-1.5 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              {noplanInTodo && (
                <>
                  <button type="button" onClick={suggestFromAllocation} className="px-2.5 py-0.5 rounded-md border border-slate-400 bg-white text-slate-800 hover:bg-slate-50">להציע מספרים לפי ההקצאה השנתית</button>
                  <span className="text-xs text-slate-600">(מחלק את מספר הפגישות השנתי מהכרטיס על פני חודשי השנה)</span>
                  {suggestionCount > 0 && (
                    <>
                      <button type="button" onClick={applySuggestions} className="px-2.5 py-0.5 rounded-md border border-blue-600 bg-blue-600 text-white hover:bg-blue-700">לאשר את ההצעות ({suggestionCount})</button>
                      <button type="button" onClick={() => { setSuggestions({}); setSuggestNote(""); }} className="px-2.5 py-0.5 rounded-md border border-slate-400 bg-white text-slate-800 hover:bg-slate-50">לבטל את ההצעות</button>
                    </>
                  )}
                </>
              )}
              {carriedInTodo && carriedOpen && (
                <span className="flex items-center gap-1">
                  <span>חסרות מלפני הסבב, לכולם:</span>
                  <button type="button" onClick={() => setOfferAll(true)} className="px-2 py-0.5 rounded-md border border-slate-400 bg-white text-slate-800 hover:bg-slate-50">לבקש בסבב</button>
                  <button type="button" onClick={() => setOfferAll(false)} className="px-2 py-0.5 rounded-md border border-slate-400 bg-white text-slate-800 hover:bg-slate-50">לא עכשיו</button>
                </span>
              )}
              {zeroIds.length > 0 && (
                <button type="button" onClick={() => requestConfirm(zeroIds)}
                  className="px-2.5 py-0.5 rounded-md bg-emerald-600 text-white font-semibold hover:bg-emerald-700">
                  אין פגישה בתקופת הסבב — אישור לכולם ({zeroIds.length})
                </button>
              )}
              {readyIds.length > 1 && (
                <button type="button" onClick={confirmAllReady}
                  className="px-2.5 py-0.5 rounded-md bg-emerald-600 text-white font-semibold hover:bg-emerald-700">
                  אישור לכל המוכנים ({readyIds.length})
                </button>
              )}
            </div>
            {suggestNote && noplanInTodo && <p role="status" className="text-slate-800">{suggestNote}</p>}
          </div>
        )}
      </div>
    </section>
  );

  // The border between the two areas: drag it (or ←/→ on it) to widen one at the other's expense.
  // split = the "תקינים" area's share, in percent. The page is RTL, so "תקינים" is the right one.
  function dragSplit(e) {
    const box = splitBoxRef.current?.getBoundingClientRect();
    if (!box) return;
    setSplit(clampSplit(((box.right - e.clientX) / box.width) * 100));
  }
  const splitter = (
    <div role="separator" aria-orientation="vertical" tabIndex={0} aria-label="הגבול בין &quot;תקינים&quot; ל&quot;דורשים התייחסות&quot; — גררו כדי להרחיב צד אחד"
      aria-valuemin={SPLIT_MIN} aria-valuemax={SPLIT_MAX} aria-valuenow={Math.round(split)}
      title="גררו כדי להרחיב צד אחד. לחיצה כפולה — חצי חצי."
      onPointerDown={e => { e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId); }}
      onPointerMove={e => { if (e.currentTarget.hasPointerCapture(e.pointerId)) dragSplit(e); }}
      onDoubleClick={() => setSplit(50)}
      onKeyDown={e => {
        if (e.key === "ArrowLeft") { e.preventDefault(); setSplit(s => clampSplit(s + 5)); }
        if (e.key === "ArrowRight") { e.preventDefault(); setSplit(s => clampSplit(s - 5)); }
      }}
      className="group row-span-2 cursor-col-resize touch-none flex items-center justify-center rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500">
      <span aria-hidden="true" className="w-1 h-16 rounded-full bg-slate-300 group-hover:bg-blue-500 group-focus-visible:bg-blue-500" />
    </div>
  );

  return (
    <div className={`flex flex-col gap-3 h-full min-h-0 ${loading ? "opacity-60" : ""}`}>
      <p className="text-slate-700">
        כאן קובעים כמה פגישות כל בית ספר צריך לקבוע בסבב. המספרים נלקחו מתוכנית העבודה בכרטיס של כל בית ספר.
        מטפלים רק בבתי הספר שב"דורשים התייחסות", עד שכולם עוברים ל"תקינים".
      </p>
      <p className="text-slate-700">
        <span aria-hidden="true">🏫</span> צבעוני = פגישה פיזית (היועץ מגיע לבית הספר); אפור = מרחוק. לחיצה על הבית בתא מחליפה. כשבחודש יש כמה פגישות, ה־− וה־+ קובעים כמה מהן פיזיות. את ימי השטח קובעים בשלב הבא.
      </p>

      {decideError && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{decideError}</p>}
      {rowError && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{rowError}</p>}
      {attempted && todoCount > 0 && (
        <p role="alert" className="text-sm bg-red-50 text-red-700 rounded-lg px-3 py-2">
          כדי להמשיך, "דורשים התייחסות" צריך להיות ריק. {todoCount === 1 ? "נשאר בו בית ספר אחד" : `נשארו בו ${todoCount} בתי ספר`}:
          טפלו בבעיות ולחצו "אישור", או החריגו מהסבב בית ספר שלא צריך בו פגישה.
        </p>
      )}

      {(overlaps || []).map(o => {
        const ids = o.shared_school_ids;
        const allOut = ids.every(id => excludedIds.has(id));
        return (
          <div key={o.round_id} className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
            <span>
              ⚠ הסבב "{o.name}" (<bdi>{formatDateDMY(o.start_date)}</bdi>–<bdi>{formatDateDMY(o.end_date)}</bdi>) כבר כולל {ids.length} מבתי הספר האלה — אותה פגישה עלולה להיספר בשני הסבבים.
            </span>
            <button type="button" onClick={() => toggleExcluded(ids, !allOut)}
              className="text-xs px-2.5 py-1 rounded-md border border-amber-400 bg-white hover:bg-amber-100">
              {allOut ? "להחזיר אותם לסבב הזה" : "להוציא אותם מהסבב הזה"}
            </button>
          </div>
        );
      })}

      <div>
        <label htmlFor="round-plan-search" className="sr-only">חיפוש בית ספר</label>
        <input id="round-plan-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש לפי שם, סמל, עיר או בעלות..."
          className="w-full text-sm border border-slate-300 rounded-lg px-3 py-1.5" />
      </div>

      {!narrow ? (
        <div ref={splitBoxRef} className="grid flex-1 min-h-[360px]"
          style={{ gridTemplateColumns: `minmax(0, ${split}fr) 0.75rem minmax(0, ${100 - split}fr)`, gridTemplateRows: "auto minmax(0, 1fr)" }}>
          {okPanel}{splitter}{todoPanel}
        </div>
      ) : (
        <div className="flex flex-col gap-2 h-[70vh] min-h-[420px]">
          <div role="tablist" aria-label="אזורים" className="flex gap-1">
            {[["todo", `דורשים התייחסות (${todoCount})`], ["ok", `תקינים (${areas.ok.length})`]].map(([v, l]) => (
              <button key={v} type="button" role="tab" aria-selected={tab === v} onClick={() => setTab(v)}
                className={`flex-1 text-sm px-2 py-2 rounded-lg font-medium ${tab === v ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-700"}`}>{l}</button>
            ))}
          </div>
          <div className="flex flex-1 min-h-0">{tab === "ok" ? okPanel : todoPanel}</div>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1 rounded-xl border-2 border-slate-300 bg-white px-4 py-2 text-center">
        <span className="text-slate-700"><b className="text-slate-900">{active.length}</b> בתי ספר בסבב · <b className="text-slate-900">{totalMeetings}</b> פגישות בסבב</span>
        {areas.none.length > 0 && (
          <button type="button" onClick={() => setNoneOpen(true)} className="text-blue-700 hover:underline">
            {areas.none.length === 1 ? "בית ספר אחד לא צריך" : `${areas.none.length} בתי ספר לא צריכים`} פגישה בסבב הזה — הצגה
          </button>
        )}
      </div>

      {noneOpen && (
        <SmallDialog id="plan-none-title" title="לא צריכים פגישה בסבב הזה" subtitle="בתי הספר האלה בסבב, אבל לא יתבקשו לקבוע פגישה." onClose={() => setNoneOpen(false)}>
          {areas.none.length ? (
            <ul className="flex flex-col divide-y divide-slate-100">
              {areas.none.map(r => (
                <li key={r.school_id} className="py-2 flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <span className="font-medium text-slate-800">{r.school_name}</span>
                    <span className="block text-xs text-slate-600">{[schoolTitle(r), r.city].filter(Boolean).join(" · ")}</span>
                    <span className="block text-slate-700">{noneReason(r, excludedIds, zoneOf(r))}</span>
                  </div>
                  {["self", "zero_ok"].includes(zoneOf(r)) && (
                    <button type="button" onClick={() => askAnyway(r)}
                      className="text-sm px-2.5 py-1 rounded-md border border-slate-400 bg-white hover:bg-slate-50 whitespace-nowrap">לבקש ממנו בכל זאת</button>
                  )}
                  {excludedIds.has(r.school_id) && (
                    <button type="button" onClick={() => toggleExcluded([r.school_id], false)}
                      className="text-sm px-2.5 py-1 rounded-md border border-slate-400 bg-white hover:bg-slate-50 whitespace-nowrap">להחזיר לסבב</button>
                  )}
                </li>
              ))}
            </ul>
          ) : <p className="text-slate-600">כל בתי הספר חזרו לסבב.</p>}
        </SmallDialog>
      )}
      {questionsFor && byId.get(questionsFor.sid) && (() => {
        const row = byId.get(questionsFor.sid);
        const items = clarifyItems(row, answers);
        const others = items.filter(i => i.kind !== "meeting").sort((x, y) => Number(y.open) - Number(x.open));
        return (
          <SchoolYearMeetingsModal school={row} academicYear={academicYear} startDate={startDate}
            heading="שאלות" onlyIds={questionsFor.ids}
            intro={items.some(i => i.open && !i.soft)
              ? "המערכת צריכה לדעת אילו פגישות לספור כדי להבין את מצב בית הספר מול תוכנית העבודה, וכך לדעת מה לבקש ממנו בסבב."
              : "יש פגישות שלא ברור אם בוצעו. המערכת צריכה לדעת זאת כדי להבין את מצב בית הספר מול תוכנית העבודה, וכך לדעת מה להציע עבורו."}
            extra={<>
              {decideError && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{decideError}</p>}
              {others.length > 0 && <ul className="flex flex-col gap-2">{others.map(item => <li key={item.key}>{questionBox(item, row)}</li>)}</ul>}
            </>}
            onChanged={() => meetingChanged(row.school_id)} onClose={() => setQuestionsFor(null)}
            renderQuestion={meetingId => {
              const item = items.find(i => i.kind === "meeting" && String(i.q.id) === String(meetingId));
              return item && !item.soft ? questionBox(item, row) : null;
            }} />
        );
      })()}
      {confirmFor && (() => {
        const list = confirmFor.map(id => byId.get(id)).filter(Boolean);
        const asked = list.filter(r => softOpen(r).length);
        const clean = list.filter(r => !softOpen(r).length).map(r => r.school_id);
        const one = list.length === 1;
        return (
          <SmallDialog id="plan-confirm-title" title={one ? `להעביר את ${list[0]?.school_name} ל"תקינים"?` : `להעביר ${list.length} בתי ספר ל"תקינים"?`}
            subtitle="יש פגישה שלא ברור אם בוצעה. אפשר להעביר בכל זאת, אבל כדאי לבדוק קודם." onClose={() => setConfirmFor(null)}>
            <div className="flex flex-col gap-3">
              <ul className="flex flex-col gap-2">
                {asked.map(r => (
                  <li key={r.school_id} className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2">
                    {!one && <b className="block text-slate-800">{r.school_name}</b>}
                    {softOpen(r).map(item => (
                      <span key={item.key} className="block text-slate-800">
                        {problemLabel(item, r)}{" "}
                        <span className="text-slate-700">{item.q.date >= startDate
                          ? "בלי תשובה היא תיחשב לפגישה של הסבב, ולא תתבקש פגישה במקומה."
                          : "בלי תשובה היא לא תיחשב כפגישה שבוצעה לפני הסבב."}</span>
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
              <div className="flex flex-wrap gap-2 justify-end">
                <button type="button" onClick={() => setConfirmFor(null)} className="px-4 py-1.5 rounded-lg border border-slate-400 hover:bg-slate-50">ביטול</button>
                {one && (
                  <button type="button" onClick={() => { setConfirmFor(null); openQuestions(list[0]); }}
                    className="px-4 py-1.5 rounded-lg border border-blue-600 text-blue-700 font-semibold hover:bg-blue-50">לבדוק עכשיו</button>
                )}
                {!one && clean.length > 0 && (
                  <button type="button" onClick={() => { confirmIds(clean); setConfirmFor(null); }}
                    className="px-4 py-1.5 rounded-lg border border-emerald-600 text-emerald-800 font-semibold hover:bg-emerald-50">רק את {clean.length} בלי שאלה</button>
                )}
                <button type="button" onClick={() => { confirmIds(list.map(r => r.school_id)); setConfirmFor(null); }}
                  className="px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold hover:bg-emerald-700">{one ? "להעביר בכל זאת" : "להעביר את כולם בכל זאת"}</button>
              </div>
            </div>
          </SmallDialog>
        );
      })()}
      {allocationFor && byId.get(allocationFor) && (() => {
        const row = byId.get(allocationFor);
        const lines = allocationLines(row);
        return (
          <SmallDialog id="plan-allocation-title" title={`הקצאת פגישות — ${row.school_name}`} subtitle={`${schoolTitle(row)} · ${academicYear}`} onClose={() => setAllocationFor(null)}>
            <ul className="flex flex-col gap-3">
              {lines.map(l => (
                <li key={l.part}>
                  <b className="text-slate-800">{PLAN_PART_LABELS[l.part]}</b>
                  {!l.requested ? <span className="text-slate-500"> · לא מבוקש בסבב הזה</span> : (
                    <>
                      <span> · {l.allocation > 0 ? `${l.allocation} פגישות בשנה` : "אין הקצאה בכרטיס"}</span>
                      {cardYear(row, l.part) && (
                        <span className={`block ${l.allocation > 0 && yearTotal(cardYear(row, l.part)) !== l.allocation ? "text-amber-800 font-semibold" : "text-slate-700"}`}>
                          בתוכנית העבודה לכל השנה: {yearTotal(cardYear(row, l.part))}
                          {l.allocation > 0 && yearTotal(cardYear(row, l.part)) !== l.allocation ? " — ⚠ לא תואם את ההקצאה" : ""}
                        </span>
                      )}
                      <span className="block text-slate-700">
                        עד הסבב {l.held} · בסבב {l.inRound ?? "?"}{l.after > 0 ? ` · נקבעו אחרי הסבב ${l.after}` : ""}
                        {l.left !== null && (l.left >= 0
                          ? <> · נשארו לשאר השנה <b>{l.left}</b></>
                          : <b className="text-amber-800"> · ⚠ חריגה של {-l.left} {-l.left === 1 ? "פגישה" : "פגישות"}</b>)}
                      </span>
                    </>
                  )}
                </li>
              ))}
              {!lines.length && <li className="text-slate-500">לא הוגדר סוג שירות בכרטיס.</li>}
            </ul>
          </SmallDialog>
        );
      })()}
      {flagFor && byId.get(flagFor) && (
        <SmallDialog id="plan-flag-title" title={`העברה ל"דורשים התייחסות" — ${byId.get(flagFor).school_name}`}
          subtitle="בית הספר יעבור לצד של הבעיות, כדי שלא תשכחו לבדוק אותו. המספרים שלו לא משתנים." onClose={() => setFlagFor(null)}>
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <label htmlFor="plan-flag-reason" className="font-medium text-slate-800">מה הסיבה? (לא חובה)</label>
              <textarea id="plan-flag-reason" rows={3} value={flagReason} onChange={e => setFlagReason(e.target.value)} maxLength={300}
                placeholder='למשל: לבדוק עם המזכירה אם הפגישה מ־25/11 התקיימה' className="border border-slate-400 rounded-lg px-3 py-2" />
              <p className="text-xs text-slate-600">בעמודה "בעיות" יופיע "הועבר ידנית" והסיבה. כשהבדיקה תסתיים, לחצו בשורה שלו "אישור" כדי להחזיר אותו ל"תקינים".</p>
            </div>
            <div className="flex flex-wrap gap-2 justify-end">
              <button type="button" onClick={() => setFlagFor(null)} className="px-4 py-1.5 rounded-lg border border-slate-400 hover:bg-slate-50">ביטול</button>
              <button type="button" onClick={() => { flagRow(flagFor, flagReason); setFlagFor(null); }}
                className="px-4 py-1.5 rounded-lg bg-red-600 text-white font-semibold hover:bg-red-700">העבר ל"דורשים התייחסות"</button>
            </div>
          </div>
        </SmallDialog>
      )}
      {excludeFor && byId.get(excludeFor) && (
        <SmallDialog id="plan-exclude-title" title={`להחריג את ${byId.get(excludeFor).school_name} מהסבב?`} onClose={() => setExcludeFor(null)}>
          <div className="flex flex-col gap-3">
            <ul className="list-disc pr-5 flex flex-col gap-1 text-slate-800">
              <li>בית הספר יצא מהסבב: הוא לא יתבקש לקבוע פגישה, ולא ייספר בסבב.</li>
              <li>הוא יופיע ברשימה "לא צריכים פגישה בסבב הזה" (מתחת לטבלאות), ומשם אפשר להחזיר אותו לסבב.</li>
              <li>בשלב "בתי ספר" הוא יסומן "הוצא ידנית".</li>
              <li>כרטיס בית הספר והפגישות שלו לא משתנים.</li>
            </ul>
            <div className="flex flex-wrap gap-2 justify-end">
              <button type="button" onClick={() => setExcludeFor(null)} className="px-4 py-1.5 rounded-lg border border-slate-400 hover:bg-slate-50">ביטול</button>
              <button type="button" onClick={() => { excludeRow(excludeFor); setExcludeFor(null); }}
                className="px-4 py-1.5 rounded-lg bg-red-600 text-white font-semibold hover:bg-red-700">אישור — החרג מהסבב</button>
            </div>
          </div>
        </SmallDialog>
      )}
      {addPartFor && (
        <AddPartDialog row={addPartFor.row} part={addPartFor.part} users={orgUsers}
          onAdd={async entry => {
            await onPartAddition(addPartFor.row.school_id, addPartFor.part, entry);
            setFocusCell(`plan-${addPartFor.row.school_id}-${addPartFor.part}-${addPartFor.month}`);
          }} onClose={() => setAddPartFor(null)} />
      )}
      {meetingsFor && (
        <SchoolYearMeetingsModal school={byId.get(meetingsFor.school_id) || meetingsFor} academicYear={academicYear} startDate={startDate}
          onChanged={() => meetingChanged(meetingsFor.school_id)} onClose={() => setMeetingsFor(null)}
          renderQuestion={meetingId => {
            const row = byId.get(meetingsFor.school_id) || meetingsFor;
            const item = clarifyItems(row, answers).find(i => i.kind === "meeting" && String(i.q.id) === String(meetingId));
            return item && !item.soft ? questionBox(item, row) : null;
          }} />
      )}
      {planEdit && (
        <MeetingPlanModal
          types={cardPlanTypes(planEdit.row)}
          plan={planEdit.plan}
          school={planEdit.school}
          inheritedParticipants={planEdit.inheritedParticipants}
          inheritedFromYear={planEdit.inheritedFromYear}
          allocations={planEdit.allocations}
          title={`תוכנית עבודה — ${planEdit.row.school_name} (${schoolTitle(planEdit.row)})`}
          academicYear={academicYear}
          saving={planSaving}
          error={planError}
          saveLabel="שמור בכרטיס בית הספר"
          onSave={savePlan}
          onClose={() => setPlanEdit(null)}
        />
      )}
    </div>
  );
}
