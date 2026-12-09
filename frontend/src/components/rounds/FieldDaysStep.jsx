import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { createPortal } from "react-dom";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import FieldDayDeleteDialog from "./FieldDayDeleteDialog";
import DirectStyleDateInput from "../tasks/DirectStyleDateInput";
import { DatePickerPopover } from "../meetings/DatePickerPopover";
import { formatDateDMY } from "../tasks/taskShared";
import { ColumnHeaderFilter, buildRowComparator, passesAllColumnFilters } from "../table/columnFilters";
import { PLAN_PART_LABELS } from "./roundsShared";

// "ימי שטח" — the board of the round setup's step after "כמה פגישות" (a round by the work plan).
// One tab per month, then two halves:
//   right — every in-person meeting (school + type + month), with Excel-style header filters
//           (columnFilters.jsx, like the home screen), check boxes and "לשייך ליום" for all checked;
//   left  — per advisor: their meetings grouped by city (or district / ownership / meeting type —
//           "עמודות להצגה"), the days each group needs, and the advisor's field days (add / delete /
//           "להציע תאריכים"). "הוסף תאריך" on a group's row makes the date a field day of the
//           advisor and adds it to that group's meetings only.
// A school books a meeting only on the days assigned to it (school_plan[sid][part].field_days),
// so every meeting needs one (else "הבא" is blocked — onStatus). Field days belong to the advisor,
// not to the round: POST /rounds/field-days-preview / -suggest, POST/DELETE /rounds/field-days.
// meetings = {sid: {part: {months, physical, field_days, field_day_offer, field_day_hours, field_day_offer_hours}}};
// onAssign(key "sid|part|MM", {days, offer, hours, offerHours}) — chosen / offered dates and their hours;
// onMakeRemote([{school_id, parts}], month).

const WEEKDAYS = ["א'", "ב'", "ג'", "ד'", "ה'", "ו'", "ש'"];
const MONTH_NAMES = {
  "09": "ספטמבר", "10": "אוקטובר", "11": "נובמבר", "12": "דצמבר", "01": "ינואר", "02": "פברואר",
  "03": "מרץ", "04": "אפריל", "05": "מאי", "06": "יוני", "07": "יולי", "08": "אוגוסט",
};
const todayIso = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const weekday = iso => WEEKDAYS[new Date(`${iso}T12:00:00`).getDay()];
const dayLabel = iso => `${weekday(iso)} ${formatDateDMY(iso)}`;
const hhmm = minutes => `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
const hoursText = pair => (pair ? `${pair[0]}–${pair[1]}` : "");
// An hours range always reads left to right ("08:00–12:00"), also inside Hebrew text.
const Hours = ({ pair }) => <span dir="ltr" className="inline-block">{hoursText(pair)}</span>;
const hoursNum = minutes => Math.round((minutes / 60) * 10) / 10;
const hours = minutes => (hoursNum(minutes) === 1 ? "שעה אחת" : `${hoursNum(minutes)} שעות`);
const meetingsText = n => (n === 1 ? "פגישה אחת" : `${n} פגישות`);
// "none" (no day yet) shows only as the red row + the summary line under the step.
const PROBLEM_TEXT = {
  not_field_day: "הימים שלה אינם ימי שטח של כל היועצים שמגיעים.",
  short_hours: "בכל התאריכים שלה טווח השעות קצר מאורך הפגישה.",
};

// What the advisors' tables can be grouped by — only what decides where an advisor travels to.
const GROUP_COLUMNS = [
  { key: "city", label: "עיר" },
  { key: "district", label: "מחוז" },
  { key: "authority", label: "בעלות" },
  { key: "part", label: "סוג פגישה" },
];
const GROUP_STORAGE_KEY = "roundFieldDaysGroupBy";
// The meetings area's share of the width (%), dragged on the border between the halves.
const SPLIT_KEY = "roundFieldDaysSplit", SPLIT_MIN = 25, SPLIT_MAX = 75, SPLIT_DEFAULT = 55;
const clampSplit = v => Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, v));
const groupValue = (m, key) => (key === "part" ? PLAN_PART_LABELS[m.part] : m[key]) || "";

const MEETING_COLUMNS = [
  { key: "name", label: "בית ספר", fmt: "text" },
  { key: "symbol", label: "סמל מוסד", fmt: "text" },
  { key: "authority", label: "בעלות", fmt: "text" },
  { key: "city", label: "עיר", fmt: "text" },
  { key: "district", label: "מחוז", fmt: "text" },
  { key: "part", label: "סוג פגישה", fmt: "text" },
  { key: "advisor", label: "יועץ", fmt: "textMulti" },
  { key: "minutes", label: "משך", fmt: "hours" },
  { key: "days", label: "בחירת תאריכים אפשריים", fmt: "textMulti" },
];
const SHOWN_COLUMNS = MEETING_COLUMNS.filter(c => c.key !== "district"); // district: filter target only

function loadGroupBy() {
  try {
    const v = JSON.parse(localStorage.getItem(GROUP_STORAGE_KEY) || "null");
    if (Array.isArray(v) && v.length && v.every(k => GROUP_COLUMNS.some(c => c.key === k))) return v;
  } catch { /* private mode etc. */ }
  return ["city"];
}

const DISMISSED_KEY = "fieldDaySuggestionsDismissed";
function readDismissed() {
  try { return new Set(JSON.parse(localStorage.getItem(DISMISSED_KEY) || "[]")); } catch { return new Set(); }
}

export default function FieldDaysStep({ body, meetings, onStatus, onAssign, onMakeRemote, onHoursPerDay, onMoveMeeting }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [month, setMonth] = useState(null);
  const [hoursPerDay, setHoursPerDay] = useState(6);
  useEffect(() => { onHoursPerDay?.(Number(hoursPerDay) || 6); }, [hoursPerDay]); // eslint-disable-line react-hooks/exhaustive-deps
  const [suggestion, setSuggestion] = useState(null); // {month, advisorId, days: [...]}
  const [suggesting, setSuggesting] = useState(null);
  const [busy, setBusy] = useState(null);
  const [draftDay, setDraftDay] = useState({}); // {advisor_id: date}
  const [confirmDelete, setConfirmDelete] = useState(null); // {id, aid, day, links?} — FieldDayDeleteDialog
  const [groupBy, setGroupBy] = useState(loadGroupBy);
  const [groupMenu, setGroupMenu] = useState(false);
  const [advisorTab, setAdvisorTab] = useState(null); // the advisor shown on the left (null = the first with something to handle)
  const [columnFilters, setColumnFilters] = useState({});
  const [sortSpecs, setSortSpecs] = useState([]);
  const [openFilterKey, setOpenFilterKey] = useState(null);
  const [checked, setChecked] = useState(() => new Set());
  const [bulkDay, setBulkDay] = useState("");
  const [bulkMsg, setBulkMsg] = useState("");
  useEffect(() => {
    if (!bulkMsg) return undefined;
    const t = setTimeout(() => setBulkMsg(""), 5000);
    return () => clearTimeout(t);
  }, [bulkMsg]);
  const [groupAdd, setGroupAdd] = useState(null); // {aid, key, group, anchor} — the row whose "הוסף תאריך" calendar is open
  const [rowMenu, setRowMenu] = useState(null); // {m, top, left} — the meeting whose ⋯ menu is open
  const [confirmRemote, setConfirmRemote] = useState(null); // the meeting to make remote
  const [picker, setPicker] = useState(null); // the meeting whose "+" (dates) window is open
  const [hoursEdit, setHoursEdit] = useState(null); // {group, day, label} — a row date's hours window
  const [travelEdit, setTravelEdit] = useState(null); // {aid, fd} — a field day's "זמן נסיעה בין פגישות"
  // "הצעות לחיסכון בנסיעות" put aside with "לא עכשיו" (this browser only): "key|day".
  const [dismissed, setDismissed] = useState(readDismissed);
  function dismiss(s) {
    const next = new Set(dismissed).add(`${s.key}|${s.day}`);
    setDismissed(next);
    try { localStorage.setItem(DISMISSED_KEY, JSON.stringify([...next].slice(-300))); } catch { /* private window */ }
  }
  // The ⋯ menu floats above the page (portal, fixed): inside the table's scroll box it made the
  // box scroll and cut the frozen headers. Like any floating menu it closes on scroll.
  useEffect(() => {
    if (!rowMenu) return undefined;
    const close = e => { if (!e.target.closest?.("[data-row-menu]")) setRowMenu(null); };
    const onScroll = () => setRowMenu(null);
    document.addEventListener("mousedown", close);
    document.addEventListener("scroll", onScroll, true);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("scroll", onScroll, true); };
  }, [rowMenu]);
  const splitBoxRef = useRef(null);
  const [split, setSplit] = useState(() => {
    try { const v = Number(localStorage.getItem(SPLIT_KEY)); return v >= SPLIT_MIN && v <= SPLIT_MAX ? v : SPLIT_DEFAULT; } catch { return SPLIT_DEFAULT; }
  });
  const [narrow, setNarrow] = useState(() => typeof window !== "undefined" && window.innerWidth < 1024);
  useEffect(() => {
    const onResize = () => setNarrow(window.innerWidth < 1024);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  useEffect(() => { try { localStorage.setItem(SPLIT_KEY, String(Math.round(split))); } catch { /* ignore */ } }, [split]);
  const meetingsKey = JSON.stringify(meetings);
  const bodyKey = JSON.stringify(body);
  const hasMeetings = Object.keys(meetings).length > 0;

  useEffect(() => {
    if (!hasMeetings) { setData({ months: [], advisors: {}, ok: true }); onStatus?.({ ok: true, loading: false, meetings: 0, days: 0, missing: 0 }); return; }
    let stale = false;
    setError("");
    onStatus?.({ ok: false, loading: true });
    axios.post("/rounds/field-days-preview", { ...body, school_ids: Object.keys(meetings), meetings, hours_per_day: Number(hoursPerDay) || 6 })
      .then(r => {
        if (stale) return;
        setData(r.data);
        const all = r.data.months.flatMap(m => m.meetings);
        const days = new Set(Object.values(r.data.advisors).flatMap(a => a.days.map(d => d.day))).size;
        const missing = r.data.months.reduce((s, m) => s + m.problems.length, 0);
        onStatus?.({ ok: r.data.ok, loading: false, meetings: all.reduce((s, x) => s + x.count, 0), days, missing });
      })
      .catch(() => { if (!stale) { setError("טעינת ימי השטח נכשלה."); onStatus?.({ ok: false, loading: false }); } });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meetingsKey, bodyKey, reload, hoursPerDay]);

  useEffect(() => {
    try { localStorage.setItem(GROUP_STORAGE_KEY, JSON.stringify(groupBy)); } catch { /* ignore */ }
  }, [groupBy]);

  const months = data?.months || [];
  const current = months.find(m => m.month === month) || months[0];
  useEffect(() => {
    if (current && current.month !== month) setMonth(current.month);
  }, [current?.month]);
  // Another month: its own selection and filters.
  useEffect(() => { setChecked(new Set()); setColumnFilters({}); setBulkMsg(""); setGroupAdd(null); }, [current?.month]);

  const advisorName = id => (id === "__none__" ? "בלי יועץ בכרטיס" : data?.advisors?.[id]?.name || "יועץ");
  const inMonth = d => current && d >= current.start && d <= current.end;
  const daysOf = aid => (data?.advisors?.[aid]?.days || []).filter(d => inMonth(d.day));
  const capacity = (Number(hoursPerDay) || 6) * 60;
  const problems = new Map((current?.problems || []).map(p => [p.key, p.reason]));

  const baseRows = useMemo(() => (current?.meetings || []).map(m => ({
    m,
    filterValues: {
      name: m.school_name, symbol: m.symbol, authority: m.authority, city: m.city, district: m.district,
      part: PLAN_PART_LABELS[m.part], advisor: m.advisor_ids.map(advisorName), minutes: m.minutes,
      days: m.days.map(dayLabel),
    },
  })), [current, data]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = useMemo(() => {
    const out = baseRows.filter(r => passesAllColumnFilters(r, columnFilters, MEETING_COLUMNS));
    const cmp = buildRowComparator(sortSpecs, MEETING_COLUMNS);
    return sortSpecs.length ? out.sort(cmp) : out;
  }, [baseRows, columnFilters, sortSpecs]);

  if (!hasMeetings) {
    return (
      <div className="flex flex-col gap-2">
        <p className="text-slate-700">אין בסבב פגישות פיזיות, ולכן לא צריך ימי שטח. כל הפגישות יהיו מרחוק.</p>
        <p className="text-slate-600">רוצים פגישה פיזית? חזרו לשלב "כמה פגישות לכל בית ספר" ולחצו על 🏫 בתא של הפגישה.</p>
      </div>
    );
  }
  if (!data && !error) return <p role="status" aria-label="טוען ימי שטח" className="text-slate-500">טוען את ימי השטח...</p>;

  const checkedMeetings = (current?.meetings || []).filter(m => checked.has(m.key));
  const advisorsOfMonth = current ? [...new Set(current.meetings.flatMap(m => m.advisor_ids))].filter(a => a !== "__none__") : [];
  // The advisor's meetings that can't be booked yet (the same problems as the month's tab).
  const advisorTodo = aid => (current?.meetings || []).filter(m => m.advisor_ids.includes(aid) && problems.has(m.key)).length;
  const shownAid = advisorsOfMonth.includes(advisorTab) ? advisorTab
    : (advisorsOfMonth.find(aid => advisorTodo(aid) > 0) ?? advisorsOfMonth[0]);

  // --- actions ---------------------------------------------------------------------------------
  // Two lists per meeting: the dates OFFERED to it (its row's dates on the left — the supply) and
  // the dates CHOSEN for it on the right (field_days — what the school may book). Unticking a date
  // on the right leaves the offer; removing a date from a row on the left removes both.
  // A combined גפן+שוטף meeting ("gefen_current") keeps the same settings in both parts — read its גפן one.
  const entryOf = m => meetings[m.school_id]?.[m.part] ?? (m.part === "gefen_current" ? meetings[m.school_id]?.gefen : undefined);
  const ownOffer = m => entryOf(m)?.field_day_offer?.[m.month] ?? m.days;
  const uniqSorted = list => [...new Set(list)].sort();
  // A row of the advisor's table (city etc. — "עמודות להצגה") offers its dates to ALL its meetings,
  // whatever each one stored (e.g. a meeting whose dates were set before rows kept their own).
  const groupKeyOf = (aid, m) => `${aid}|${groupBy.map(k => groupValue(m, k)).join("|")}`;
  const rowSupply = new Map(); // advisor|row → Set of dates
  for (const m of current?.meetings || []) {
    for (const aid of m.advisor_ids) {
      const k = groupKeyOf(aid, m);
      if (!rowSupply.has(k)) rowSupply.set(k, new Set());
      for (const day of ownOffer(m)) rowSupply.get(k).add(day);
    }
  }
  const offerOf = m => uniqSorted([...ownOffer(m), ...m.advisor_ids.flatMap(aid => [...(rowSupply.get(groupKeyOf(aid, m)) || [])])]);
  // Hours ({date: ["HH:MM", "HH:MM"]}): the row's for each offered date, and the school's own.
  const stored = (m, field) => entryOf(m)?.[field]?.[m.month] || {};
  const rowHoursMap = new Map(); // advisor|row → {date: hours}
  for (const m of current?.meetings || []) {
    for (const aid of m.advisor_ids) {
      const k = groupKeyOf(aid, m);
      rowHoursMap.set(k, { ...stored(m, "field_day_offer_hours"), ...(rowHoursMap.get(k) || {}) });
    }
  }
  const rowHoursOf = m => Object.assign({}, ...m.advisor_ids.map(aid => rowHoursMap.get(groupKeyOf(aid, m)) || {}));
  const ownHoursOf = m => stored(m, "field_day_hours");
  const hoursFor = (m, day) => ownHoursOf(m)[day] || rowHoursOf(m)[day] || null;
  const pick = (obj, keys) => Object.fromEntries(Object.entries(obj).filter(([k]) => keys.includes(k)));
  // One write per meeting: what isn't given stays; hours only for dates still in their list.
  function assign(m, { days = m.days, offer = offerOf(m), hours = ownHoursOf(m), offerHours = rowHoursOf(m) } = {}) {
    const d = uniqSorted(days), o = uniqSorted([...offer, ...d]);
    onAssign(m.key, { days: d, offer: o, hours: pick(hours, d), offerHours: pick(offerHours, o) });
  }
  // The days a meeting can take: those all its visiting advisors are in the field.
  const usableDays = m => (m.advisor_ids.length
    ? daysOf(m.advisor_ids[0]).map(d => d.day).filter(day => m.advisor_ids.every(aid => daysOf(aid).some(x => x.day === day)))
    : []);
  // A date offered to some of an advisor's meetings belongs to them; a field day offered to none
  // yet (added below the advisor's table, or by a suggestion) is offered to all the advisor's meetings.
  const offeredBy = new Map(); // advisor → Set of dates offered to one of their meetings
  for (const m of current?.meetings || []) {
    for (const aid of m.advisor_ids) {
      if (!offeredBy.has(aid)) offeredBy.set(aid, new Set());
      for (const day of offerOf(m)) offeredBy.get(aid).add(day);
    }
  }
  // A day added for a row that no row offers any more (e.g. left from a draft that wasn't saved)
  // belongs to nobody: it's offered nowhere — only a general day (source null) goes to everyone.
  const isRowDay = (aid, day) => daysOf(aid).some(d => d.day === day && d.source === "row");
  const optionsOf = m => uniqSorted([
    ...offerOf(m), ...m.days,
    ...usableDays(m).filter(day => m.advisor_ids.every(aid => !offeredBy.get(aid)?.has(day) && !isRowDay(aid, day))),
  ]);
  // The "+" window of a meeting: its chosen dates and its own hours, all at once.
  function saveMeetingDays(m, days, hours) {
    assign(m, { days, hours });
    setPicker(null);
  }
  // A row's hours for one date (null = no limit): on every meeting of the row; a school's own
  // hours are cut to them.
  function setRowHours(group, day, pair) {
    const toMin = t => Number(t.slice(0, 2)) * 60 + Number(t.slice(3));
    for (const m of group.items) {
      const offerHours = { ...rowHoursOf(m) };
      const hours = { ...ownHoursOf(m) };
      if (pair) {
        offerHours[day] = pair;
        if (hours[day]) {
          const lo = Math.max(toMin(hours[day][0]), toMin(pair[0])), hi = Math.min(toMin(hours[day][1]), toMin(pair[1]));
          if (lo < hi) hours[day] = [hhmm(lo), hhmm(hi)]; else delete hours[day];
        }
      } else {
        delete offerHours[day];
      }
      assign(m, { offerHours, hours });
    }
    setHoursEdit(null);
  }
  function bulkAssign(add) {
    if (!bulkDay) return;
    let done = 0, skipped = 0;
    for (const m of checkedMeetings) {
      if (add && !usableDays(m).includes(bulkDay)) { skipped += 1; continue; }
      if (add && m.days.includes(bulkDay)) { done += 1; continue; }
      if (!add && !m.days.includes(bulkDay)) continue;
      if (add) assign(m, { days: [...m.days, bulkDay], offer: [...offerOf(m), bulkDay] });
      else assign(m, { days: m.days.filter(d => d !== bulkDay) });
      done += 1;
    }
    setBulkMsg(add
      ? `${done === 1 ? "שויכה פגישה אחת" : `שויכו ${done} פגישות`} ל־${dayLabel(bulkDay)}${skipped ? ` · ${skipped === 1 ? "פגישה אחת דולגה" : `${skipped} דולגו`} (זה לא יום שטח של היועץ שלהן)` : ""}.`
      : `הוסר ${dayLabel(bulkDay)} מ־${done === 1 ? "פגישה אחת" : `${done} פגישות`}.`);
  }
  // "הוסף תאריך" of a group row: the date becomes a field day of the advisor, OFFERED to that
  // row's meetings only — each school's choice is made with its "+" on the right.
  async function addGroupDay(aid, group, day) {
    setBusy(`group-${aid}-${group.key}`);
    try {
      await addFieldDays([aid], day, "row");
      for (const m of group.items) assign(m, { offer: [...offerOf(m), day] });
      setGroupAdd(null);
      setReload(n => n + 1);
    } catch {
      setError("הוספת התאריך נכשלה. נסו שוב.");
    } finally {
      setBusy(null);
    }
  }
  // ✕ on a row's date: no longer offered to that row's meetings (nor chosen for them). A field day
  // that was added for a row (source "row") and that no other row of the advisor offers any more
  // is deleted too — it isn't a general field day of the advisor. A general one stays.
  async function removeGroupDay(aid, group, day) {
    const inGroup = new Set(group.items.map(m => m.key));
    for (const m of group.items) {
      if (offerOf(m).includes(day) || m.days.includes(day)) assign(m, { days: m.days.filter(d => d !== day), offer: offerOf(m).filter(d => d !== day) });
    }
    const fieldDay = daysOf(aid).find(d => d.day === day);
    const stillUsed = current.meetings.some(m => !inGroup.has(m.key) && m.advisor_ids.includes(aid) && (offerOf(m).includes(day) || m.days.includes(day)));
    if (fieldDay?.source !== "row" || stillUsed) return;
    setBusy(fieldDay.id);
    try {
      await axios.delete(`/rounds/field-days/${fieldDay.id}`);
      setReload(n => n + 1);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      // Sent links still offer the day: never deleted silently — the delete window shows them.
      if (detail?.code === "field_day_in_links") setConfirmDelete({ id: fieldDay.id, aid, day, links: detail.links });
      else setError("הסרת יום השטח של היועץ נכשלה. אפשר למחוק אותו ידנית ב\"ימי השטח של\" היועץ.");
    } finally {
      setBusy(null);
    }
  }
  // source "row" = added for a row of the board (removed with it); none = a general field day.
  async function addFieldDays(advisorIds, day, source) {
    for (const aid of advisorIds) await axios.post("/rounds/field-days", { advisor_id: aid, days: [day], ...(source ? { source } : {}) });
  }
  async function addDay(aid) {
    setBusy(`add-${aid}`);
    try {
      await addFieldDays([aid], draftDay[aid]);
      setDraftDay(prev => ({ ...prev, [aid]: "" }));
      setReload(n => n + 1);
    } catch {
      setError("הוספת יום השטח נכשלה. נסו שוב.");
    } finally {
      setBusy(null);
    }
  }
  // After FieldDayDeleteDialog deleted the day: it leaves the advisor's meetings on the board too.
  function dayDeleted({ aid, day }) {
    for (const m of current.meetings) {
      if (m.advisor_ids.includes(aid) && (offerOf(m).includes(day) || m.days.includes(day))) {
        assign(m, { days: m.days.filter(d => d !== day), offer: offerOf(m).filter(d => d !== day) });
      }
    }
    setConfirmDelete(null);
    setReload(n => n + 1);
  }
  async function suggest(aid) {
    setSuggesting(aid);
    setError("");
    try {
      const r = await axios.post("/rounds/field-days-suggest", { ...body, school_ids: Object.keys(meetings), meetings, month: current.month, hours_per_day: Number(hoursPerDay) || 6 });
      setSuggestion({ month: current.month, advisorId: aid, days: (r.data.days || []).filter(d => d.advisor_ids.includes(aid)) });
    } catch {
      setError("ההצעה נכשלה. נסו שוב.");
    } finally {
      setSuggesting(null);
    }
  }
  // Approving: the days become field days of their advisors, offered to the meetings of their row.
  async function approve(days) {
    setBusy("approve");
    const byKey = Object.fromEntries(current.meetings.map(m => [m.key, m]));
    try {
      for (const d of days) await addFieldDays(d.advisor_ids, d.date, "row"); // a suggestion is per city
      const added = {};
      for (const d of days) for (const key of d.meeting_keys) added[key] = [...(added[key] || []), d.date];
      for (const [key, dates] of Object.entries(added)) if (byKey[key]) assign(byKey[key], { offer: [...offerOf(byKey[key]), ...dates] }); // offered; chosen with "+"
      setSuggestion(s => (s ? { ...s, days: s.days.filter(x => !days.includes(x)) } : s));
      setReload(n => n + 1);
    } catch {
      setError("שמירת ההצעה נכשלה. חלק מהימים אולי כבר נשמרו — בדקו את הרשימה.");
      setReload(n => n + 1);
    } finally {
      setBusy(null);
    }
  }

  function toggleGroupColumn(key) {
    setGroupBy(prev => {
      const next = prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key];
      return next.length ? GROUP_COLUMNS.map(c => c.key).filter(k => next.includes(k)) : prev;
    });
  }

  // --- render ----------------------------------------------------------------------------------
  const allChecked = rows.length > 0 && rows.every(r => checked.has(r.m.key));
  const bulkOptions = [...new Set(checkedMeetings.flatMap(m => m.advisor_ids))]
    .flatMap(aid => daysOf(aid).map(d => ({ day: d.day, aid })));

  return (
    <div className="flex flex-col gap-3">
      <p className="text-slate-700">
        משמאל: לכל יועץ, לאן הוא צריך לנסוע וכמה ימים — מוסיפים תאריכים לכל שורה (עיר וכו'). מימין: כל הפגישות הפיזיות — בלחיצה על + בוחרים לכל בית ספר מתוך התאריכים של השורה שלו. בית הספר יוכל לקבוע רק בתאריכים שנבחרו לו.
      </p>
      {error && <p role="alert" className="text-red-700 bg-red-50 rounded-lg px-3 py-2">{error} <button type="button" className="underline" onClick={() => setReload(n => n + 1)}>לטעון מחדש</button></p>}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div role="tablist" aria-label="חודשי הסבב" className="flex flex-wrap gap-2">
          {months.map(m => (
            // A month with nothing to handle is green (like "תקינים" in the previous step); the
            // selected tab is marked by a blue ring on top of either look.
            <button key={m.month} role="tab" type="button" aria-selected={current?.month === m.month} onClick={() => setMonth(m.month)}
              className={`px-3 py-1.5 rounded-lg border-2 font-bold ${m.problems.length === 0
                ? "border-emerald-700 bg-emerald-700 text-white"
                : current?.month === m.month ? "border-blue-600 bg-blue-50 text-blue-900" : "border-slate-200 bg-white text-slate-700"}
                ${current?.month === m.month && m.problems.length === 0 ? "ring-2 ring-blue-600 ring-offset-2" : ""}`}>
              {MONTH_NAMES[m.month]}{m.problems.length > 0 && <span className="text-red-600"> · {m.problems.length} לטיפול</span>}
            </button>
          ))}
        </div>
        <span className="flex items-center gap-2">
          <label htmlFor="fd-hours" className="text-slate-700">יום שטח =</label>
          <input id="fd-hours" type="number" min="1" max="12" value={hoursPerDay} onChange={e => setHoursPerDay(e.target.value)}
            className="w-16 border border-slate-300 rounded-lg px-2 py-1" />
          <span className="text-slate-700">שעות פגישה</span>
        </span>
      </div>
      {current && onMoveMeeting && (() => {
        const ideas = (data?.suggestions || []).filter(s => s.to_month === current.month && !dismissed.has(`${s.key}|${s.day}`));
        if (!ideas.length) return null;
        return (
          <section aria-labelledby="fd-ideas" className="rounded-xl border border-emerald-300 bg-emerald-50/60 p-3 flex flex-col gap-2">
            <h3 id="fd-ideas" className="font-bold text-emerald-900">הצעות לחיסכון בנסיעות</h3>
            <p className="text-sm text-emerald-900">יש פגישות פיזיות בחודש מאוחר יותר, בעיר שהיועץ כבר נוסע אליה החודש. הקדמה שלהן ליום השטח חוסכת נסיעה נוספת. (ההשוואה לפי שם העיר בלבד.)</p>
            <ul className="flex flex-col gap-1.5">
              {ideas.map(s => (
                <li key={`${s.key}|${s.day}`} className="flex flex-wrap items-center justify-between gap-2 bg-white rounded-lg border border-emerald-200 px-2 py-1.5 text-sm">
                  <span>
                    <b>{s.school_name}</b> ({s.city}) · פגישת {PLAN_PART_LABELS[s.part]} של {MONTH_NAMES[s.from_month]} → ליום השטח של {advisorName(s.advisor_id)} ב{s.city} ב־{dayLabel(s.day)}. חוסך נסיעה ל{s.city} ב{MONTH_NAMES[s.from_month]}.
                  </span>
                  <span className="flex gap-2">
                    <button type="button" onClick={() => onMoveMeeting(s.school_id, s.part, s.from_month, s.to_month, s.day)}
                      className="px-2.5 py-1 rounded-md bg-emerald-700 text-white">להקדים</button>
                    <button type="button" onClick={() => dismiss(s)} className="px-2.5 py-1 rounded-md border border-slate-400 bg-white">לא עכשיו</button>
                  </span>
                </li>
              ))}
            </ul>
          </section>
        );
      })()}
      {current && (
        <div role="tabpanel" ref={splitBoxRef} className={narrow ? "flex flex-col gap-4" : "grid items-start"}
          style={narrow ? undefined : { gridTemplateColumns: `minmax(0, ${split}fr) 0.75rem minmax(0, ${100 - split}fr)` }}>
          {/* Right: the in-person meetings */}
          <section aria-labelledby="fd-meetings" className="bg-white border border-black rounded-xl p-3 flex flex-col gap-2 min-w-0">
            <h3 id="fd-meetings" className="font-bold text-slate-800 min-h-[2.5rem] flex items-center">פגישות פיזיות ב{MONTH_NAMES[current.month]} - {rows.length}</h3>
            {Object.keys(columnFilters).length > 0 && (
              <p className="text-sm text-blue-800 bg-blue-50 rounded-lg px-2 py-1 flex items-center gap-2">
                מוצגות רק חלק מהפגישות.
                <button type="button" className="underline" onClick={() => setColumnFilters({})}>להציג את כולן</button>
              </p>
            )}
            {checked.size > 0 && (
              <div role="group" aria-label="פעולה על הפגישות המסומנות" className="flex flex-wrap items-center gap-2 bg-violet-50 border border-violet-200 rounded-lg px-2 py-1.5">
                <span className="font-semibold text-violet-900">{checked.size === 1 ? "סומנה פגישה אחת" : `סומנו ${checked.size} פגישות`}</span>
                <label htmlFor="fd-bulk-day" className="sr-only">יום שטח</label>
                <select id="fd-bulk-day" value={bulkDay} onChange={e => setBulkDay(e.target.value)} className="border border-slate-300 rounded-md px-2 py-1 bg-white">
                  <option value="">בחרו יום...</option>
                  {[...new Map(bulkOptions.map(o => [o.day, o])).values()].sort((a, b) => a.day.localeCompare(b.day)).map(o => (
                    <option key={o.day} value={o.day}>{dayLabel(o.day)} · {bulkOptions.filter(x => x.day === o.day).map(x => advisorName(x.aid)).join(" + ")}</option>
                  ))}
                </select>
                <button type="button" disabled={!bulkDay} onClick={() => bulkAssign(true)} className="px-2.5 py-1 rounded-md bg-violet-600 text-white disabled:opacity-40">לשייך ליום</button>
                <button type="button" disabled={!bulkDay} onClick={() => bulkAssign(false)} className="px-2.5 py-1 rounded-md border border-slate-400 bg-white disabled:opacity-40">להסיר את היום</button>
                <button type="button" onClick={() => { setChecked(new Set()); setBulkMsg(""); }} className="px-2.5 py-1 rounded-md border border-slate-400 bg-white">ניקוי סימון</button>
              </div>
            )}
            {/* Its own scroll box with frozen headers (sticky thead). */}
            <div className="overflow-auto max-h-[70vh] border border-slate-100 rounded-lg">
              <table className="w-full text-sm border-collapse [&_th]:border [&_td]:border [&_th]:border-slate-200 [&_td]:border-slate-200">
                <thead className="bg-slate-50 text-slate-600 sticky top-0 z-10 shadow-[0_1px_0_#e2e8f0]">
                  <tr>
                    <th scope="col" className="px-2 py-2">
                      <input type="checkbox" checked={allChecked} aria-label="לסמן את כל הפגישות המוצגות"
                        onChange={() => setChecked(prev => {
                          const n = new Set(prev);
                          for (const r of rows) allChecked ? n.delete(r.m.key) : n.add(r.m.key);
                          return n;
                        })} className="accent-violet-600" />
                    </th>
                    {SHOWN_COLUMNS.map(col => (
                      <th key={col.key} scope="col" className="text-right px-2 py-2 whitespace-nowrap font-semibold">
                        <div className="inline-flex items-center gap-1">
                          <span>{col.label}</span>
                          <ColumnHeaderFilter colDef={col} columnFilters={columnFilters} setColumnFilters={setColumnFilters}
                            sortSpecs={sortSpecs} setSortSpecs={setSortSpecs} openKey={openFilterKey} setOpenKey={setOpenFilterKey}
                            baseDisplayRows={baseRows} allFilterMeta={MEETING_COLUMNS} />
                        </div>
                      </th>
                    ))}
                    <th scope="col" className="px-1 py-2"><span className="sr-only">פעולות</span></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {rows.map(({ m }) => {
                    const problem = problems.get(m.key);
                    const options = optionsOf(m);
                    return (
                      <tr key={m.key} className={problem ? "bg-red-50" : checked.has(m.key) ? "bg-violet-50/50" : ""}>
                        <td className="px-2 py-1.5 align-top">
                          <input type="checkbox" checked={checked.has(m.key)} aria-label={`סימון ${m.school_name}`}
                            onChange={() => setChecked(prev => { const n = new Set(prev); n.has(m.key) ? n.delete(m.key) : n.add(m.key); return n; })}
                            className="accent-violet-600" />
                        </td>
                        <th scope="row" className="text-right font-medium px-2 py-1.5 align-top">{m.school_name}</th>
                        <td className="px-2 py-1.5 align-top">{m.symbol || "—"}</td>
                        <td className="px-2 py-1.5 align-top">{m.authority || "—"}</td>
                        <td className="px-2 py-1.5 align-top">{m.city || "—"}</td>
                        <td className="px-2 py-1.5 align-top">{PLAN_PART_LABELS[m.part]}{m.count > 1 ? ` ×${m.count}` : ""}</td>
                        <td className="px-2 py-1.5 align-top">{m.advisor_ids.map(advisorName).join(" + ") || "—"}</td>
                        <td className="px-2 py-1.5 align-top whitespace-nowrap">{hours(m.minutes)}</td>
                        <td className="px-2 py-1.5 align-top min-w-[9.5rem]">
                          {/* Only the chosen dates (+ their hours); "+" opens the choice from the row's dates. */}
                          <div role="group" aria-label={`ימים לפגישה של ${m.school_name}`} className="flex flex-wrap items-center gap-1">
                            {m.days.map(day => (
                              <button key={day} type="button" onClick={() => setPicker(m)} aria-label={`${dayLabel(day)}${hoursFor(m, day) ? ` ${hoursText(hoursFor(m, day))}` : ""} — שינוי התאריכים של ${m.school_name}`}
                                className="px-2 py-0.5 rounded-full bg-violet-600 text-white whitespace-nowrap hover:bg-violet-700">
                                {dayLabel(day)}{hoursFor(m, day) && <span className="opacity-90"> · <Hours pair={hoursFor(m, day)} /></span>}
                              </button>
                            ))}
                            {options.length > 0 && (
                              <button type="button" onClick={() => setPicker(m)} aria-label={`בחירת תאריכים ל${m.school_name}`} title="בחירת תאריכים"
                                className="w-7 h-7 rounded-full border border-violet-400 text-violet-700 bg-white hover:bg-violet-50 text-lg leading-none">+</button>
                            )}
                            {options.length === 0 && <span className="text-slate-700">יש להגדיר ליועץ ימי שטח שמהם ניתן יהיה לבחור.</span>}
                          </div>
                          {PROBLEM_TEXT[problem] && <span className="block mt-1 text-red-700">{PROBLEM_TEXT[problem]}</span>}
                        </td>
                        <td className="px-1 py-1.5 align-top" data-row-menu>
                          <button type="button" aria-haspopup="menu" aria-expanded={rowMenu?.m.key === m.key} aria-label={`פעולות נוספות לפגישה של ${m.school_name}`}
                            onClick={e => {
                              const r = e.currentTarget.getBoundingClientRect();
                              setRowMenu(cur => (cur?.m.key === m.key ? null : { m, top: r.bottom + 4, left: r.left }));
                            }}
                            className="px-2 py-0.5 rounded-md text-lg leading-none text-slate-600 hover:bg-slate-100">⋯</button>
                        </td>
                      </tr>
                    );
                  })}
                  {rows.length === 0 && <tr><td colSpan={SHOWN_COLUMNS.length + 2} className="px-3 py-4 text-center text-slate-500">אין פגישות שמתאימות לסינון.</td></tr>}
                </tbody>
              </table>
            </div>
            {bulkMsg && <p role="status" className="text-sm text-slate-700">{bulkMsg}</p>}
          </section>

          {!narrow && (
            // The border between the halves: drag it (or ←/→ on it) to widen one at the other's expense.
            <div role="separator" aria-orientation="vertical" tabIndex={0} aria-label="הגבול בין הפגישות ליועצים — גררו כדי להרחיב צד אחד"
              aria-valuemin={SPLIT_MIN} aria-valuemax={SPLIT_MAX} aria-valuenow={Math.round(split)}
              title="גררו כדי להרחיב צד אחד. לחיצה כפולה — חצי חצי."
              onPointerDown={e => { e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId); }}
              onPointerMove={e => {
                if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
                const box = splitBoxRef.current?.getBoundingClientRect();
                if (box) setSplit(clampSplit(((box.right - e.clientX) / box.width) * 100));
              }}
              onDoubleClick={() => setSplit(50)}
              onKeyDown={e => {
                if (e.key === "ArrowLeft") { e.preventDefault(); setSplit(s => clampSplit(s + 5)); }
                if (e.key === "ArrowRight") { e.preventDefault(); setSplit(s => clampSplit(s - 5)); }
              }}
              className="group self-stretch cursor-col-resize touch-none flex items-start justify-center pt-24 rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500">
              <span aria-hidden="true" className="w-1 h-16 rounded-full bg-slate-300 group-hover:bg-blue-500 group-focus-visible:bg-blue-500 sticky top-24" />
            </div>
          )}

          {/* Left: per advisor */}
          <section aria-labelledby="fd-advisors" className={`bg-white border border-black rounded-xl p-3 flex flex-col gap-2 min-w-0 ${narrow ? "order-first" : ""}`}>
            {/* One tab per advisor (like the months): green = every school of theirs can book. */}
            <div className="flex flex-wrap items-center gap-2 min-h-[2.5rem]">
              <h3 id="fd-advisors" className="font-bold text-slate-800">היועצים</h3>
              <div role="tablist" aria-label="היועצים של החודש" className="flex flex-wrap gap-2">
                {advisorsOfMonth.map(aid => {
                  const todo = advisorTodo(aid);
                  const selected = aid === shownAid;
                  return (
                    <button key={aid} role="tab" type="button" aria-selected={selected} aria-controls="fd-advisor-panel" onClick={() => setAdvisorTab(aid)}
                      className={`px-3 py-1 rounded-lg border-2 font-bold ${todo === 0
                        ? "border-emerald-700 bg-emerald-700 text-white"
                        : selected ? "border-blue-600 bg-blue-50 text-blue-900" : "border-slate-200 bg-white text-slate-700"}
                        ${selected && todo === 0 ? "ring-2 ring-blue-600 ring-offset-2" : ""}`}>
                      {advisorName(aid)}{todo > 0 && <span className="text-red-600"> · {todo} לטיפול</span>}
                    </button>
                  );
                })}
              </div>
              <div className="relative ms-auto">
                <button type="button" aria-expanded={groupMenu} aria-controls="fd-group-menu" onClick={() => setGroupMenu(o => !o)}
                  className="px-2.5 py-1 rounded-lg border border-slate-400 bg-white hover:bg-slate-50">עמודות להצגה ▾</button>
                {groupMenu && (
                  <div id="fd-group-menu" className="absolute left-0 z-20 mt-1 w-56 bg-white border border-slate-300 rounded-lg shadow-lg p-2 flex flex-col gap-1"
                    onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setGroupMenu(false); } }}>
                    <span className="text-sm text-slate-600 px-1">לקבץ את הפגישות של כל יועץ לפי:</span>
                    {GROUP_COLUMNS.map(c => (
                      <label key={c.key} className="flex items-center gap-2 px-1 py-1 rounded hover:bg-slate-50 cursor-pointer">
                        <input type="checkbox" checked={groupBy.includes(c.key)} onChange={() => toggleGroupColumn(c.key)} className="accent-blue-600" />
                        {c.label}
                      </label>
                    ))}
                    <button type="button" onClick={() => setGroupMenu(false)} className="self-start text-sm px-3 py-1 rounded border border-slate-400">סגירה</button>
                  </div>
                )}
              </div>
            </div>

            {advisorsOfMonth.filter(aid => aid === shownAid).map(aid => {
              const own = current.meetings.filter(m => m.advisor_ids.includes(aid));
              const groups = [...own.reduce((map, m) => {
                const key = groupBy.map(k => groupValue(m, k)).join("|");
                const g = map.get(key) || { key, items: [] };
                g.items.push(m);
                return map.set(key, g);
              }, new Map()).values()].sort((a, b) => b.items.reduce((s, m) => s + m.minutes, 0) - a.items.reduce((s, m) => s + m.minutes, 0));
              const sg = suggestion?.month === current.month && suggestion.advisorId === aid ? suggestion.days : null;
              return (
                <div key={aid} id="fd-advisor-panel" role="tabpanel" aria-label={advisorName(aid)} className="flex flex-col gap-2">
                  <table className="w-full text-sm border-collapse [&_th]:border [&_td]:border [&_th]:border-slate-200 [&_td]:border-slate-200">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        {groupBy.map(k => <th key={k} scope="col" className="text-right px-2 py-1">{GROUP_COLUMNS.find(c => c.key === k).label}</th>)}
                        <th scope="col" className="text-right px-2 py-1">פגישות</th>
                        <th scope="col" className="text-right px-2 py-1">משך כולל</th>
                        <th scope="col" className="text-right px-2 py-1">ימים מומלצים</th>
                        <th scope="col" className="px-2 py-1"><span className="sr-only">פעולה</span></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {groups.map(g => {
                        const gm = g.items.reduce((s, m) => s + m.minutes, 0);
                        const label = groupBy.map(k => groupValue(g.items[0], k) || "לא ידוע").join(" · ");
                        const open = groupAdd?.aid === aid && groupAdd.key === g.key;
                        return (
                          <Fragment key={g.key}>
                            <tr>
                              {groupBy.map(k => <td key={k} className="px-2 py-1 font-medium">{groupValue(g.items[0], k) || "לא ידוע"}</td>)}
                              <td className="px-2 py-1">{g.items.reduce((s, m) => s + m.count, 0)}</td>
                              <td className="px-2 py-1 whitespace-nowrap">{hours(gm)}</td>
                              <td className="px-2 py-1">{Math.ceil(gm / capacity)}</td>
                              <td className="px-2 py-1 text-left">
                                <span className="inline-flex flex-wrap items-center justify-end gap-1">
                                {uniqSorted(g.items.flatMap(offerOf)).map(day => {
                                  const rowHours = Object.assign({}, ...g.items.map(rowHoursOf))[day] || null;
                                  const fd = (data?.advisors?.[aid]?.days || []).find(d => d.day === day);
                                  // Plain text; ✕ and "הגדר טווח שעות" show on hover / keyboard focus.
                                  return (
                                    <span key={day} className="group/day relative inline-flex flex-col items-center px-1.5 py-0.5 whitespace-nowrap text-slate-800">
                                      <span className="font-medium">{dayLabel(day)}</span>
                                      {fd?.travel_minutes > 0 && (
                                        <button type="button" onClick={() => setTravelEdit({ aid, fd })}
                                          aria-label={`זמן נסיעה בין פגישות ב${dayLabel(day)}: ${fd.travel_minutes} דקות — שינוי`}
                                          className="text-xs px-1.5 rounded border border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100">🚗 {fd.travel_minutes} דק'</button>
                                      )}
                                      {rowHours && (
                                        <button type="button" onClick={() => setHoursEdit({ group: g, day, label })}
                                          aria-label={`טווח השעות של ${dayLabel(day)} ב${label}: ${hoursText(rowHours)} — שינוי`}
                                          className="text-xs px-1.5 rounded border border-blue-300 bg-blue-50 text-blue-800 hover:bg-blue-100"><Hours pair={rowHours} /></button>
                                      )}
                                      {/* Removes the date from this row's meetings only; the field day itself stays. */}
                                      <button type="button" onClick={() => removeGroupDay(aid, g, day)}
                                        aria-label={`הסרת ${dayLabel(day)} מהפגישות של ${advisorName(aid)} ב${label}`}
                                        className="absolute -top-1.5 -left-1.5 w-4 h-4 rounded-full bg-white border border-slate-400 text-slate-700 hover:text-red-600 hover:border-red-500 text-[10px] leading-none flex items-center justify-center opacity-0 group-hover/day:opacity-100 focus:opacity-100">✕</button>
                                      <span className="absolute top-full z-10 flex flex-col gap-0.5 opacity-0 pointer-events-none group-hover/day:opacity-100 group-hover/day:pointer-events-auto focus-within:opacity-100 focus-within:pointer-events-auto">
                                        <button type="button" onClick={() => setHoursEdit({ group: g, day, label })}
                                          aria-label={`הגדר טווח שעות ל${dayLabel(day)} ב${label}`}
                                          className="text-xs px-1.5 py-0.5 rounded border border-slate-400 bg-white text-slate-800 shadow-sm whitespace-nowrap">
                                          הגדר טווח שעות
                                        </button>
                                        {fd && !(fd.travel_minutes > 0) && (
                                          <button type="button" onClick={() => setTravelEdit({ aid, fd })}
                                            aria-label={`זמן נסיעה בין פגישות של ${advisorName(aid)} ב${dayLabel(day)}`}
                                            className="text-xs px-1.5 py-0.5 rounded border border-slate-400 bg-white text-slate-800 shadow-sm whitespace-nowrap">
                                            זמן נסיעה
                                          </button>
                                        )}
                                      </span>
                                    </span>
                                  );
                                })}
                                {/* Opens the calendar right away; the picked day is added to this row only. */}
                                <button type="button" aria-expanded={open} aria-haspopup="dialog" disabled={busy === `group-${aid}-${g.key}`}
                                  onClick={e => setGroupAdd(open ? null : { aid, key: g.key, group: g, anchor: { current: e.currentTarget } })}
                                  className="text-blue-700 hover:underline whitespace-nowrap disabled:opacity-50"
                                  aria-label={`הוספת תאריך לפגישות של ${advisorName(aid)} ב${label}`}>הוסף תאריך</button>
                                </span>
                              </td>
                            </tr>
                          </Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                  {(() => {
                    // A hint only (the hours of a day are an estimate): fewer field days than the
                    // meetings' hours suggest. What blocks is a meeting with no date (the tab's "לטיפול").
                    const recommended = groups.reduce((s, g) => s + Math.ceil(g.items.reduce((x, m) => x + m.minutes, 0) / capacity), 0);
                    const set = daysOf(aid).filter(d => d.source !== "row" || offeredBy.get(aid)?.has(d.day)).length; // not "לא בשום שורה"
                    return set < recommended && (
                      <p role="note" className="text-sm bg-amber-50 text-amber-900 rounded-lg px-3 py-1.5">
                        הוגדרו {set === 1 ? "יום שטח אחד" : `${set} ימי שטח`} בחודש, ולפי שעות הפגישות מומלצים {recommended}.
                      </p>
                    );
                  })()}

                  <div className="flex flex-col gap-1.5 mt-6">
                    <span className="font-semibold text-slate-800">ימי השטח של {advisorName(aid)}</span>
                    <div className="flex flex-wrap gap-1.5">
                      {daysOf(aid).length === 0 && !sg?.length && <span className="text-slate-600">עוד אין ימים בחודש הזה.</span>}
                      {daysOf(aid).map(d => {
                        const assigned = own.filter(m => m.days.includes(d.day));
                        const dm = assigned.reduce((s, m) => s + m.minutes, 0);
                        return (
                          <span key={d.id} className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-sm border ${dm > capacity ? "bg-amber-50 border-amber-400" : "bg-violet-50 border-violet-200"}`}>
                            <b>{dayLabel(d.day)}</b> · {meetingsText(assigned.reduce((s, m) => s + m.count, 0))} · {hoursNum(dm)} ש'{dm > capacity && " ⚠"}
                            {d.source === "row" && !offeredBy.get(aid)?.has(d.day) && <span className="text-slate-500">· לא בשום שורה</span>}
                            <button type="button" aria-label={`מחיקת יום השטח ${formatDateDMY(d.day)} של ${advisorName(aid)}`}
                              onClick={() => setConfirmDelete({ id: d.id, aid, day: d.day })} className="text-slate-500 hover:text-red-600">✕</button>
                          </span>
                        );
                      })}
                      {(sg || []).map((d, i) => (
                        <span key={`sg-${i}`} className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-sm border border-dashed border-blue-500 bg-blue-50 text-blue-900">
                          מוצע: <b>{dayLabel(d.date)}</b> · {d.city || "—"} · {meetingsText(d.meeting_keys.length)}
                          <button type="button" disabled={busy === "approve"} onClick={() => approve([d])} className="px-1.5 rounded border border-blue-500 bg-white">לאשר</button>
                        </span>
                      ))}
                    </div>
                    {sg && (sg.length
                      ? (
                        <span className="flex gap-2">
                          <button type="button" disabled={busy === "approve"} onClick={() => approve(sg)} className="px-2.5 py-1 rounded-md bg-blue-600 text-white">לאשר את כל ההצעה</button>
                          <button type="button" onClick={() => setSuggestion(null)} className="px-2.5 py-1 rounded-md border border-slate-400 bg-white">לבטל את ההצעה</button>
                        </span>
                      )
                      : <span className="text-sm text-slate-600">אין מה להציע: לכל הפגישות של היועץ כבר יש ימים, או שאין תאריכים פנויים.</span>)}
                    <span className="flex flex-wrap items-end gap-2">
                      <span className="flex flex-col gap-0.5">
                        <label htmlFor={`fd-add-${aid}`} className="text-sm text-slate-700">הוספת תאריך</label>
                        <DirectStyleDateInput id={`fd-add-${aid}`} value={draftDay[aid] || ""} minDate={current.start} maxDate={current.end}
                          onChange={v => setDraftDay(prev => ({ ...prev, [aid]: v }))} />
                      </span>
                      <button type="button" disabled={!draftDay[aid] || busy === `add-${aid}`} onClick={() => addDay(aid)}
                        className="text-sm px-3 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-40">הוספה</button>
                      <button type="button" disabled={suggesting === aid} onClick={() => suggest(aid)}
                        className="text-sm px-3 py-1.5 rounded-lg border border-blue-600 text-blue-700 bg-white hover:bg-blue-50 disabled:opacity-50">
                        {suggesting === aid ? "מחשב..." : "להציע תאריכים"}
                      </button>
                    </span>
                  </div>
                </div>
              );
            })}
          </section>
        </div>
      )}
      {rowMenu && createPortal(
        <div role="menu" data-row-menu dir="rtl" style={{ top: Math.min(rowMenu.top, window.innerHeight - 56), left: Math.max(8, rowMenu.left) }}
          className="fixed z-[95] w-48 bg-white border border-slate-300 rounded-lg shadow-lg p-1"
          onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setRowMenu(null); } }}>
          <button type="button" role="menuitem" autoFocus onClick={() => { const { m } = rowMenu; setRowMenu(null); setConfirmRemote(m); }}
            className="w-full text-right px-2 py-1.5 rounded hover:bg-slate-50">להפוך לפגישה מרחוק</button>
        </div>,
        document.body,
      )}
      {groupAdd && (
        <DatePickerPopover anchorRef={groupAdd.anchor} value={null}
          minDate={current.start > todayIso() ? current.start : todayIso()} maxDate={current.end}
          onClose={() => setGroupAdd(null)}
          onChange={day => { const { aid, group } = groupAdd; setGroupAdd(null); addGroupDay(aid, group, day); }} />
      )}
      {confirmDelete && (
        <FieldDayDeleteDialog fieldDayId={confirmDelete.id} deleteUrl={`/rounds/field-days/${confirmDelete.id}`} links={confirmDelete.links}
          title={`${dayLabel(confirmDelete.day)} · ${advisorName(confirmDelete.aid)}`}
          onCancel={() => setConfirmDelete(null)} onDone={() => dayDeleted(confirmDelete)} />
      )}
      {hoursEdit && (
        <HoursDialog title={`${dayLabel(hoursEdit.day)} · ${hoursEdit.label}`}
          value={Object.assign({}, ...hoursEdit.group.items.map(rowHoursOf))[hoursEdit.day] || null}
          longest={Math.max(...hoursEdit.group.items.map(m => m.length || 60))}
          onCancel={() => setHoursEdit(null)} onSave={pair => setRowHours(hoursEdit.group, hoursEdit.day, pair)} />
      )}
      {travelEdit && (
        <TravelDialog title={`${dayLabel(travelEdit.fd.day)} · ${advisorName(travelEdit.aid)}`} name={advisorName(travelEdit.aid)}
          value={travelEdit.fd.travel_minutes || 0} onCancel={() => setTravelEdit(null)}
          onSave={async minutes => {
            await axios.patch(`/rounds/field-days/${travelEdit.fd.id}/travel`, { minutes });
            setTravelEdit(null);
            setReload(n => n + 1);
          }} />
      )}
      {picker && (
        <MeetingDaysPicker meeting={picker} options={optionsOf(picker)} rowHours={rowHoursOf(picker)} ownHours={ownHoursOf(picker)}
          onCancel={() => setPicker(null)} onSave={(days, hrs) => saveMeetingDays(picker, days, hrs)} />
      )}
      {confirmRemote && (
        <MakeRemoteDialog meeting={confirmRemote} advisor={confirmRemote.advisor_ids.map(advisorName).join(" + ")}
          onCancel={() => setConfirmRemote(null)}
          onConfirm={() => {
            onMakeRemote?.([{ school_id: confirmRemote.school_id, parts: [confirmRemote.part] }], confirmRemote.month);
            setConfirmRemote(null);
          }} />
      )}
    </div>
  );
}

// "להפוך לפגישה מרחוק" asks first: the advisor won't come, and the days chosen for it are dropped.
function MakeRemoteDialog({ meeting, advisor, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="fd-remote-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-md w-full p-5 flex flex-col gap-3">
        <h2 id="fd-remote-title" className="text-lg font-bold text-slate-900">להפוך את הפגישה לפגישה מרחוק?</h2>
        <p className="text-slate-800">
          פגישת ה{PLAN_PART_LABELS[meeting.part]} של <b>{meeting.school_name}</b> ב{MONTH_NAMES[meeting.month]}.
        </p>
        <ul className="list-disc pr-5 text-slate-700 flex flex-col gap-1">
          <li>{advisor || "היועץ"} לא יגיע לבית הספר. הפגישה תהיה שיחה מרחוק.</li>
          <li>בית הספר יוכל לקבוע אותה בכל יום בחודש, ולא רק בימי שטח.</li>
          {meeting.days.length > 0 && <li>התאריכים שנבחרו לה יימחקו.</li>}
          <li>אפשר להחזיר אותה לפיזית בשלב "כמה פגישות לכל בית ספר", בלחיצה על 🏫.</li>
        </ul>
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onCancel} className="px-4 py-1.5 rounded-lg border border-slate-400 bg-white">ביטול</button>
          <button type="button" onClick={onConfirm} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white">כן, להפוך למרחוק</button>
        </div>
      </div>
    </div>
  );
}

// Half-hour steps of a field day.
const TIME_OPTIONS = Array.from({ length: 27 }, (_, i) => hhmm(7 * 60 + i * 30)); // 07:00 … 20:00
const minutesOf = t => Number(t.slice(0, 2)) * 60 + Number(t.slice(3));

function TimeSelect({ id, value, onChange, options, label }) {
  return (
    <span className="flex flex-col gap-0.5">
      <label htmlFor={id} className="text-sm text-slate-700">{label}</label>
      <select id={id} value={value} onChange={e => onChange(e.target.value)} className="border border-slate-300 rounded-md px-2 py-1 bg-white">
        {options.map(t => <option key={t} value={t}>{t}</option>)}
      </select>
    </span>
  );
}

// "זמן נסיעה" of a field day (advisor + day, every row): the advisor's meetings that day keep this
// much free between them when schools book in person — links already sent follow it at once.
const TRAVEL_OPTIONS = [0, 15, 30, 45, 60, 90];
function TravelDialog({ title, name, value, onCancel, onSave }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [minutes, setMinutes] = useState(value);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  async function save() {
    setSaving(true);
    setErr("");
    try {
      await onSave(minutes);
    } catch {
      setErr("השמירה נכשלה. נסו שוב.");
      setSaving(false);
    }
  }
  return (
    <div className="fixed inset-0 z-[90] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="fd-travel-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-sm w-full p-5 flex flex-col gap-3">
        <h2 id="fd-travel-title" className="text-lg font-bold text-slate-900">זמן נסיעה · {title}</h2>
        <p className="text-slate-700">ביום הזה יישאר בין שתי פגישות של {name} זמן לנסיעה בין בתי הספר. לדוגמה 30 דקות: אם פגישה נגמרת ב־10:00, הבאה תוכל להתחיל רק מ־10:30. חל על כל בתי הספר של {name} ביום הזה, גם על קישורים שכבר נשלחו.</p>
        <label htmlFor="fd-travel" className="flex flex-col gap-1 text-slate-800">
          זמן נסיעה בין פגישות
          <select id="fd-travel" value={minutes} onChange={e => setMinutes(Number(e.target.value))} className="border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
            {TRAVEL_OPTIONS.map(m => <option key={m} value={m}>{m ? `${m} דקות` : "בלי זמן נסיעה"}</option>)}
          </select>
        </label>
        {err && <p role="alert" className="text-red-700">{err}</p>}
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onCancel} className="px-4 py-1.5 rounded-lg border border-slate-400 bg-white">ביטול</button>
          <button type="button" disabled={saving} onClick={save} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-40">{saving ? "שומר..." : "אישור"}</button>
        </div>
      </div>
    </div>
  );
}

// "הגדר טווח שעות" of a date in a row: only these hours are offered to the row's schools that day.
function HoursDialog({ title, value, longest, onCancel, onSave }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [from, setFrom] = useState(value?.[0] || "08:00");
  const [to, setTo] = useState(value?.[1] || "12:00");
  const span = minutesOf(to) - minutesOf(from);
  return (
    <div className="fixed inset-0 z-[90] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="fd-hours-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-sm w-full p-5 flex flex-col gap-3">
        <h2 id="fd-hours-title" className="text-lg font-bold text-slate-900">טווח שעות · {title}</h2>
        <p className="text-slate-700">בתי הספר של השורה יוכלו לקבוע ביום הזה רק בשעות האלה.</p>
        <div className="flex gap-3">
          <TimeSelect id="fd-hours-from" label="משעה" value={from} onChange={setFrom} options={TIME_OPTIONS.slice(0, -1)} />
          <TimeSelect id="fd-hours-to" label="עד שעה" value={to} onChange={setTo} options={TIME_OPTIONS.slice(1)} />
        </div>
        {span <= 0 && <p role="alert" className="text-red-700">שעת הסיום צריכה להיות אחרי שעת ההתחלה.</p>}
        {span > 0 && span < longest && <p role="status" className="text-amber-800">שימו לב: פגישה של {hours(longest)} לא תיכנס בטווח הזה.</p>}
        <div className="flex flex-wrap gap-2 justify-end">
          {value && <button type="button" onClick={() => onSave(null)} className="px-3 py-1.5 rounded-lg border border-slate-400 bg-white me-auto">ללא הגבלה</button>}
          <button type="button" onClick={onCancel} className="px-4 py-1.5 rounded-lg border border-slate-400 bg-white">ביטול</button>
          <button type="button" disabled={span <= 0} onClick={() => onSave([from, to])} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-40">אישור</button>
        </div>
      </div>
    </div>
  );
}

// "+" of a meeting: which of its row's dates the school may book, and (optionally) its own hours
// in each — inside the row's hours. Nothing changes until "אישור".
function MeetingDaysPicker({ meeting, options, rowHours, ownHours, onCancel, onSave }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [days, setDays] = useState(() => new Set(meeting.days));
  const [own, setOwn] = useState(() => ({ ...ownHours }));
  const length = meeting.length || 60;
  const bounds = day => (rowHours[day] ? TIME_OPTIONS.filter(t => t >= rowHours[day][0] && t <= rowHours[day][1]) : TIME_OPTIONS);
  const tooShort = day => own[day] && days.has(day) && minutesOf(own[day][1]) - minutesOf(own[day][0]) < length;
  const invalid = [...days].some(tooShort);
  return (
    <div className="fixed inset-0 z-[90] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="fd-picker-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-lg w-full p-5 flex flex-col gap-3 max-h-[90vh] overflow-y-auto">
        <h2 id="fd-picker-title" className="text-lg font-bold text-slate-900">תאריכים ל{meeting.school_name}</h2>
        <p className="text-slate-700">פגישת {PLAN_PART_LABELS[meeting.part]} · {hours(length)}. סמנו את התאריכים שבית הספר יוכל לקבוע בהם. אפשר גם להגביל לו שעות.</p>
        <ul className="flex flex-col divide-y divide-slate-100 border border-slate-200 rounded-lg">
          {options.map(day => {
            const on = days.has(day);
            const opts = bounds(day);
            const id = `fd-pick-${day}`;
            return (
              <li key={day} className="px-3 py-2 flex flex-col gap-1.5">
                <label htmlFor={id} className="flex items-center gap-2 cursor-pointer">
                  <input id={id} type="checkbox" checked={on} className="accent-violet-600"
                    onChange={() => setDays(prev => { const n = new Set(prev); n.has(day) ? n.delete(day) : n.add(day); return n; })} />
                  <b>{dayLabel(day)}</b>
                  {rowHours[day] && <span className="text-sm text-slate-600">(השורה: <Hours pair={rowHours[day]} />)</span>}
                </label>
                {on && (
                  <span className="flex flex-wrap items-end gap-2 ps-6">
                    {own[day] ? (
                      <>
                        <TimeSelect id={`${id}-from`} label="משעה" value={own[day][0]} options={opts.slice(0, -1)}
                          onChange={v => setOwn(prev => ({ ...prev, [day]: [v, prev[day][1]] }))} />
                        <TimeSelect id={`${id}-to`} label="עד שעה" value={own[day][1]} options={opts.slice(1)}
                          onChange={v => setOwn(prev => ({ ...prev, [day]: [prev[day][0], v] }))} />
                        <button type="button" onClick={() => setOwn(prev => { const n = { ...prev }; delete n[day]; return n; })}
                          className="text-sm px-2 py-1 rounded border border-slate-400 bg-white">בלי שעות משלו</button>
                      </>
                    ) : (
                      <button type="button" onClick={() => setOwn(prev => ({ ...prev, [day]: [opts[0], opts[opts.length - 1]] }))}
                        className="text-sm px-2 py-1 rounded border border-blue-500 text-blue-700 bg-white">שעות לבית הספר הזה</button>
                    )}
                    {tooShort(day) && <span role="alert" className="text-sm text-red-700 w-full">הטווח קצר מהפגישה ({hours(length)}).</span>}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onCancel} className="px-4 py-1.5 rounded-lg border border-slate-400 bg-white">ביטול</button>
          <button type="button" disabled={invalid} onClick={() => onSave([...days], own)} className="px-4 py-1.5 rounded-lg bg-violet-600 text-white disabled:opacity-40">אישור</button>
        </div>
      </div>
    </div>
  );
}
