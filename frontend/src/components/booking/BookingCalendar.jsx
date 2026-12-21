// Month-calendar view of the times a public booking link offers (/book/:token). Display only: the
// slot objects are passed back to the caller exactly as the server sent them.

const HEBREW_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"];
export const HEBREW_WEEKDAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];

const DAY_MS = 86400000;

function parseIso(iso) {
  return new Date(iso + "T00:00:00Z");
}

function toIso(date) {
  return date.toISOString().slice(0, 10);
}

function weekdayOf(iso) {
  return parseIso(iso).getUTCDay();
}

function addDays(iso, n) {
  return toIso(new Date(parseIso(iso).getTime() + n * DAY_MS));
}

export function formatDateDDMMYYYY(iso) {
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

export function dayLabel(iso) {
  return `${HEBREW_WEEKDAYS[weekdayOf(iso)]}, ${formatDateDDMMYYYY(iso)}`;
}

// The regular offer + the "אפשרויות נוספות" offer as one list: each date once, its times sorted.
// A time offered by both lists (same start) is kept once, keeping the "closest to your request"
// mark when the requested list has it.
export function mergeBookingDays(days, requestedDays) {
  const byDate = new Map();
  for (const d of [...(days || []), ...(requestedDays || [])]) {
    const entry = byDate.get(d.date) || { date: d.date, slots: [] };
    for (const slot of d.slots || []) {
      const i = entry.slots.findIndex(s => s.start_time === slot.start_time);
      if (i === -1) entry.slots.push(slot);
      else if (slot.near) entry.slots[i] = { ...entry.slots[i], near: true };
    }
    byDate.set(d.date, entry);
  }
  return [...byDate.values()]
    .map(d => ({ ...d, slots: [...d.slots].sort((a, b) => a.start_time.localeCompare(b.start_time)) }))
    .sort((a, b) => a.date.localeCompare(b.date));
}

// Months → full week rows (a real calendar page) → one cell per weekday column. Columns are the
// weekdays that appear in the offer. "day" = has free times; "empty" = inside the offered span
// with none; "out" = another month or outside the offered span (shown faded).
function buildMonths(days) {
  if (!days.length) return { columns: [], months: [] };
  const columns = [...new Set(days.map(d => weekdayOf(d.date)))].sort((a, b) => a - b);
  const byDate = new Map(days.map(d => [d.date, d]));
  const first = days[0].date;
  const last = days[days.length - 1].date;
  const monthKeys = [...new Set(days.map(d => d.date.slice(0, 7)))];
  return {
    columns,
    months: monthKeys.map(month => {
      const monthStart = `${month}-01`;
      const [y, m] = month.split("-").map(Number);
      const monthEnd = toIso(new Date(Date.UTC(y, m, 0)));
      const from = first > monthStart ? first : monthStart;
      const to = last < monthEnd ? last : monthEnd;
      const weeks = [];
      for (let weekStart = addDays(from, -weekdayOf(from)); weekStart <= to; weekStart = addDays(weekStart, 7)) {
        weeks.push(columns.map(wd => {
          const iso = addDays(weekStart, wd);
          if (iso.slice(0, 7) !== month || iso < first || iso > last) return { iso, kind: "out" };
          const day = byDate.get(iso);
          return day ? { iso, kind: "day", day } : { iso, kind: "empty" };
        }));
      }
      return { month, weeks };
    }),
  };
}

function monthTitle(month) {
  const [y, m] = month.split("-");
  return `${HEBREW_MONTHS[parseInt(m, 10) - 1]} ${y}`;
}

function dayNumber(iso) {
  return parseInt(iso.slice(8, 10), 10);
}

export default function BookingCalendar({ days, selected, onSelect, disabled }) {
  const { columns, months } = buildMonths(days);
  // Cells touch each other: the 1px gap shows the grid's background as the dividing lines.
  const gridStyle = { gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` };

  return (
    <div className="flex flex-col gap-6">
      {months.map(({ month, weeks }) => (
        <section key={month} aria-label={monthTitle(month)}
          className="rounded-xl border border-slate-300 overflow-hidden shadow-sm">
          <h3 className="bg-slate-800 text-white text-center text-sm font-bold py-2.5">
            {monthTitle(month)}
          </h3>
          <div className="grid gap-px bg-slate-300" style={gridStyle}>
            {columns.map(wd => (
              <div key={wd} className="bg-slate-50 text-right text-xs font-bold text-slate-600 px-2 py-1.5">
                {HEBREW_WEEKDAYS[wd]}
              </div>
            ))}
            {weeks.flat().map(cell => {
              if (cell.kind === "out") {
                return (
                  <div key={cell.iso} aria-hidden="true" className="bg-white min-h-[64px] sm:min-h-[92px] p-1.5 sm:p-2">
                    <span className="text-xs sm:text-sm text-slate-300">{dayNumber(cell.iso)}</span>
                  </div>
                );
              }
              if (cell.kind === "empty") {
                return (
                  <div key={cell.iso} className="bg-slate-100 min-h-[64px] sm:min-h-[92px] p-1.5 sm:p-2 flex flex-col">
                    <span className="text-xs sm:text-sm font-semibold text-slate-400">{dayNumber(cell.iso)}</span>
                    <span className="flex-1 flex items-center justify-center text-[10px] sm:text-[11px] text-slate-400 text-center">אין מועד פנוי</span>
                  </div>
                );
              }
              const hasSelected = selected?.date === cell.iso;
              return (
                <div key={cell.iso}
                  className={`min-h-[64px] sm:min-h-[92px] p-1.5 sm:p-2 flex flex-col gap-1.5 transition-colors ${
                    hasSelected ? "bg-blue-50 ring-2 ring-inset ring-blue-500" : "bg-white"
                  }`}>
                  <span className="self-start text-xs sm:text-sm text-slate-900">
                    {dayNumber(cell.iso)}
                  </span>
                  <div className="flex-1 flex flex-col items-center justify-center gap-1">
                    {cell.day.slots.map(slot => {
                      const isSelected = hasSelected && selected.slot.start_time === slot.start_time;
                      return (
                        <div key={slot.start_time} className="flex flex-col items-center gap-0.5">
                          <button type="button" disabled={disabled}
                            onClick={() => onSelect({ date: cell.iso, slot })}
                            aria-pressed={isSelected}
                            aria-label={`${dayLabel(cell.iso)} בשעה ${slot.start_time}${slot.near ? " (הכי קרוב לבקשה שלכם)" : ""}`}
                            className={`px-1.5 sm:px-2 py-px leading-tight rounded-full border text-xs sm:text-sm font-semibold transition-colors disabled:opacity-50 ${
                              isSelected
                                ? "bg-blue-600 border-blue-600 text-white shadow-sm"
                                : "bg-green-100 border-green-300 hover:bg-green-200 text-green-900"
                            }`}>
                            {slot.start_time}
                          </button>
                          {slot.near && <span className="text-[10px] leading-tight text-slate-500 text-center">הכי קרוב לבקשה</span>}
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}

// The fixed footer's "what did I pick" line.
export function SelectionSummary({ selected }) {
  return (
    <p aria-live="polite" className="text-sm text-slate-700 flex-1 min-w-[200px]">
      {selected ? (
        <>בחרתם: <span className="font-bold text-slate-900">{dayLabel(selected.date)}</span> בשעה <span className="font-bold text-slate-900">{selected.slot.start_time}</span></>
      ) : (
        <span className="text-slate-500">בחרו שעה בלוח, ואז לחצו "אישור"</span>
      )}
    </p>
  );
}
