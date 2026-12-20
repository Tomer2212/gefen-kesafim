import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { fetchRangeBusyByDate } from "../components/meetings/dayScheduleUtils";
import { addCallItems, addOfficeItems, addOfflineItems } from "../components/performance/performanceItems";
import { PerformanceLegend, PerformanceDayCard } from "../components/performance/PerformanceDayCard";
import DateField from "../components/DateField";
import ColumnPickerButton, { loadColVisible } from "../components/tasks/ColumnPickerButton";

const INPUT_CLS = "text-sm border border-slate-200 rounded-lg px-2.5 py-1.5 outline-none focus:border-blue-400 bg-white";
const WEEKDAY_LABELS = ["יום א׳", "יום ב׳", "יום ג׳", "יום ד׳", "יום ה׳", "יום ו׳", "שבת"];
// "ימים להצגה" — key = JS getDay() (0 = Sunday); Sunday–Friday shown by default.
const WEEKDAY_COLUMNS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]
  .map((label, i) => ({ key: String(i), label, defaultVisible: i < 6 }));
const DAYS_LS_KEY = "admin_performance_days_visible";
const CALENDAR_ICON = (
  <svg aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="4" width="18" height="18" rx="2" /><line x1="16" y1="2" x2="16" y2="6" /><line x1="8" y1="2" x2="8" y2="6" /><line x1="3" y1="10" x2="21" y2="10" />
  </svg>
);

function pad(n) { return String(n).padStart(2, "0"); }
function toISODate(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function addDays(dateStr, n) {
  const d = new Date(`${dateStr}T00:00:00`);
  d.setDate(d.getDate() + n);
  return toISODate(d);
}
function startOfWeek(dateStr) {
  const d = new Date(`${dateStr}T00:00:00`);
  d.setDate(d.getDate() - d.getDay());
  return toISODate(d);
}
function formatDayLabel(dateStr) {
  const d = new Date(`${dateStr}T00:00:00`);
  return `${WEEKDAY_LABELS[d.getDay()]} ${pad(d.getDate())}/${pad(d.getMonth() + 1)}`;
}

const TODAY = toISODate(new Date());

// Single-select searchable advisor picker. Replaces a plain <select> so the user can type
// free text and have every keystroke filter the list. Reports the chosen id via onChange;
// all downstream data-loading logic keys off that id exactly as before.
function AdvisorCombobox({ id, advisors, value, onChange, disabled, loadingUsers }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const containerRef = useRef(null);

  const selected = advisors.find(u => u.id === value) || null;
  const selectedLabel = selected ? (selected.full_name || selected.email) : "";
  const filtered = advisors.filter(u =>
    !query.trim() || (u.full_name || u.email || "").toLowerCase().includes(query.trim().toLowerCase())
  );

  function pick(u) {
    onChange(u.id);
    setQuery("");
    setOpen(false);
  }

  return (
    <div
      ref={containerRef}
      className="relative"
      onBlur={e => {
        if (!containerRef.current?.contains(e.relatedTarget)) { setOpen(false); setQuery(""); }
      }}
    >
      <input
        id={id}
        type="text"
        role="combobox"
        aria-expanded={open}
        aria-controls={`${id}-listbox`}
        aria-autocomplete="list"
        autoComplete="off"
        disabled={disabled}
        className={INPUT_CLS + " w-44"}
        placeholder={loadingUsers ? "טוען..." : "בחר יועץ"}
        value={open ? query : selectedLabel}
        onFocus={() => { setOpen(true); setQuery(""); }}
        onClick={() => { setOpen(true); }}
        onChange={e => { setQuery(e.target.value); setOpen(true); }}
        onKeyDown={e => {
          if (e.key === "Escape") { setOpen(false); setQuery(""); e.currentTarget.blur(); }
          else if (e.key === "Enter" && open && filtered.length > 0) { e.preventDefault(); pick(filtered[0]); }
        }}
      />
      {open && (
        <ul
          id={`${id}-listbox`}
          role="listbox"
          className="absolute z-50 right-0 left-0 mt-1 max-h-60 overflow-y-auto border border-slate-200 rounded-lg bg-white shadow-xl py-1"
        >
          {filtered.length === 0 ? (
            <li className="px-3 py-2 text-sm text-slate-400">לא נמצאו יועצים</li>
          ) : filtered.map(u => (
            <li key={u.id} role="option" aria-selected={u.id === value}>
              <button
                type="button"
                onMouseDown={e => { e.preventDefault(); pick(u); }}
                className={`w-full text-right px-3 py-2 text-sm hover:bg-blue-50 transition-colors ${u.id === value ? "text-blue-600 font-medium" : "text-slate-700"}`}
              >
                {u.full_name || u.email}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function AdminPerformanceTab({ users, loadingUsers, loadUsers }) {
  const advisors = (users || []).filter(u => u.role === "advisor" || u.role === "manager" || u.role === "owner");

  const [advisorId, setAdvisorId] = useState("");
  const [viewMode, setViewMode] = useState("week"); // "day" | "week"
  const [anchorDate, setAnchorDate] = useState(TODAY);
  const [loading, setLoading] = useState(false);
  const [plannedByDate, setPlannedByDate] = useState({});
  const [plannedFailed, setPlannedFailed] = useState(false);
  const [actualByDate, setActualByDate] = useState({});
  const [callsError, setCallsError] = useState("");
  const [offlineError, setOfflineError] = useState("");
  const [officeError, setOfficeError] = useState("");
  const [dayVisible, setDayVisible] = useState(() => loadColVisible(WEEKDAY_COLUMNS, DAYS_LS_KEY));

  // Users are only ever fetched centrally in AdminPage when the "משתמשים"/"חיובים" tabs are
  // visited — landing on "ביצועים" directly (without visiting one of those first) would
  // otherwise leave the advisor dropdown permanently empty. Same self-load guard AdminMeetingsTab uses.
  useEffect(() => {
    if (!users || users.length === 0) loadUsers?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!advisorId && advisors.length > 0) setAdvisorId(advisors[0].id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [advisors.length]);

  // The whole week (Sun–Sat) is always loaded; "ימים להצגה" only filters what is drawn, so
  // toggling a day never refetches.
  const datesInRange = viewMode === "day"
    ? [anchorDate]
    : Array.from({ length: 7 }, (_, i) => addDays(startOfWeek(anchorDate), i));
  const shownDates = datesInRange.filter(d => dayVisible[String(new Date(`${d}T00:00:00`).getDay())]);

  useEffect(() => {
    if (!advisorId) return;
    let cancelled = false;

    async function load() {
      setLoading(true);
      setCallsError("");
      setOfflineError("");
      setOfficeError("");
      const rangeStart = datesInRange[0];
      const rangeEnd = datesInRange[datesInRange.length - 1];
      const rangeEndExclusive = addDays(rangeEnd, 1);

      // Each data source is fetched (and can fail) independently — a hiccup in one (e.g. the
      // offline-work endpoint) must never blank out the other two, and the specific failure
      // needs to stay visible instead of being swallowed by one shared try/catch.
      const plannedPromise = fetchRangeBusyByDate(advisorId, rangeStart, rangeEndExclusive);
      const callsPromise = axios.get("/calls/calls", {
        params: { date_from: `${rangeStart}T00:00:00`, date_to: `${rangeEnd}T23:59:59`, advisor_id: advisorId },
      }).catch(e => { setCallsError(e.response?.data?.detail || "שגיאה בטעינת שיחות"); return null; });
      const offlinePromise = axios.get("/performance/offline-work", {
        params: { advisor_id: advisorId, date_from: rangeStart, date_to: rangeEnd },
      }).catch(e => { setOfflineError(e.response?.data?.detail || "שגיאה בטעינת עבודה עצמאית"); return null; });
      const officePromise = axios.get("/performance/office-work", {
        params: { advisor_id: advisorId, date_from: rangeStart, date_to: rangeEnd },
      }).catch(e => { setOfficeError(e.response?.data?.detail || "שגיאה בטעינת עבודה כללית"); return null; });

      const [plannedRes, callsRes, offlineRes, officeRes] = await Promise.all([plannedPromise, callsPromise, offlinePromise, officePromise]);
      if (cancelled) return;

      if (plannedRes === null) {
        setPlannedFailed(true);
        setPlannedByDate({});
      } else {
        setPlannedFailed(false);
        setPlannedByDate(plannedRes);
      }

      const byDate = {};
      addCallItems(byDate, callsRes?.data?.calls);
      addOfflineItems(byDate, offlineRes?.data?.entries);
      addOfficeItems(byDate, officeRes?.data?.entries);
      setActualByDate(byDate);
      setLoading(false);
    }

    load();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [advisorId, viewMode, anchorDate]);

  function goPrev() { setAnchorDate(addDays(anchorDate, viewMode === "day" ? -1 : -7)); }
  function goNext() { setAnchorDate(addDays(anchorDate, viewMode === "day" ? 1 : 7)); }
  function goToday() { setAnchorDate(TODAY); }

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-xl font-bold text-slate-900">ביצועים</h1>
      </div>

      <div className="glass-card rounded-xl p-4 mb-4 relative z-40" dir="rtl">
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label htmlFor="perf-filter-advisor" className="block text-xs font-medium text-slate-500 mb-1">יועץ</label>
            <AdvisorCombobox
              id="perf-filter-advisor"
              advisors={advisors}
              value={advisorId}
              onChange={setAdvisorId}
              disabled={loadingUsers}
              loadingUsers={loadingUsers}
            />
          </div>
          <div>
            <label htmlFor="perf-filter-view" className="block text-xs font-medium text-slate-500 mb-1">תצוגה</label>
            <select id="perf-filter-view" value={viewMode} onChange={e => setViewMode(e.target.value)} className={INPUT_CLS}>
              <option value="day">יום</option>
              <option value="week">שבוע</option>
            </select>
          </div>
          <div>
            <label htmlFor="perf-filter-date" className="block text-xs font-medium text-slate-500 mb-1">תאריך</label>
            <DateField id="perf-filter-date" value={anchorDate}
              onChange={v => { if (v) setAnchorDate(v); }} className={INPUT_CLS} />
          </div>
          <div className="flex items-center gap-1 self-end">
            <button type="button" onClick={goPrev} aria-label="הקודם" className="btn-ghost text-sm px-3 py-1.5 rounded-lg">▶</button>
            <button type="button" onClick={goToday} className="btn-ghost text-sm px-3 py-1.5 rounded-lg">היום</button>
            <button type="button" onClick={goNext} aria-label="הבא" className="btn-ghost text-sm px-3 py-1.5 rounded-lg">◀</button>
          </div>
          <div className="flex flex-col items-end gap-2 self-end mr-auto">
            <ColumnPickerButton
              label="ימים להצגה"
              icon={CALENDAR_ICON}
              columns={WEEKDAY_COLUMNS}
              storageKey={DAYS_LS_KEY}
              colVisible={dayVisible}
              setColVisible={setDayVisible}
            />
            <PerformanceLegend />
          </div>
        </div>
      </div>

      {!advisorId ? (
        <div className="glass-card rounded-2xl p-12 text-center">
          <p className="text-slate-400 text-sm">{loadingUsers ? "טוען יועצים..." : "בחר יועץ כדי לצפות בביצועים שלו"}</p>
        </div>
      ) : (
        <>
          {plannedFailed && (
            <div role="alert" className="glass-card rounded-xl p-3 mb-3 text-sm text-amber-700 border border-amber-200">
              לא ניתן היה לבדוק את יומן ה-Outlook של היועץ כרגע — עמודת "מתוכנן" עשויה להיות חסרה.
            </div>
          )}
          {callsError && (
            <div role="alert" className="glass-card rounded-xl p-3 mb-3 text-sm text-red-600 border border-red-200">{callsError}</div>
          )}
          {offlineError && (
            <div role="alert" className="glass-card rounded-xl p-3 mb-3 text-sm text-red-600 border border-red-200">{offlineError}</div>
          )}
          {officeError && (
            <div role="alert" className="glass-card rounded-xl p-3 mb-3 text-sm text-red-600 border border-red-200">{officeError}</div>
          )}
          {loading ? (
            <div className="glass-card rounded-2xl p-10 flex justify-center">
              <div role="status" aria-label="טוען נתוני ביצועים"><div aria-hidden="true" className="spinner w-8 h-8" /></div>
            </div>
          ) : shownDates.length === 0 ? (
            <div className="glass-card rounded-2xl p-12 text-center">
              <p className="text-slate-400 text-sm">
                {viewMode === "day" ? "יום זה מוסתר — ניתן להציג אותו דרך 'ימים להצגה'" : "לא נבחרו ימים להצגה"}
              </p>
            </div>
          ) : (
            <div className="flex gap-4 overflow-x-auto pb-2">
              {shownDates.map(dateStr => (
                <PerformanceDayCard
                  key={dateStr}
                  dayLabel={formatDayLabel(dateStr)}
                  plannedItems={plannedByDate[dateStr] || []}
                  actualItems={actualByDate[dateStr] || []}
                  plannedFailed={plannedFailed}
                  width={viewMode === "week" ? 300 : 520}
                />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
