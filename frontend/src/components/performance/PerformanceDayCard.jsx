import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { toMinutes, fromMinutes } from "../meetings/dayScheduleUtils";
import { getStatusDisplay } from "../meetings/constants";

// Fixed time-ruler grid (07:00–19:00, 30-min slots) — unlike DayScheduleBlocks (used
// elsewhere for the compact freebusy popover), every slot here has the SAME pixel height
// regardless of how busy the day is, so block thickness is a true, comparable measure of
// duration across the whole "ביצועים" tab, and the grid stretches down as far as it needs to.
export const RULER_START_MIN = 7 * 60;
export const RULER_END_MIN = 19 * 60;
const SLOT_MIN = 30;
const SLOT_PX = 44;
const MIN_BLOCK_PX = 16;
const RULER_WIDTH_PX = 44;
const TOTAL_SLOTS = (RULER_END_MIN - RULER_START_MIN) / SLOT_MIN;
// A few extra pixels above the 07:00 line — without it, the very first hour label sits at
// top:-5px (half its own height above the grid's origin) and gets clipped by the scroll
// container, which starts clipping exactly at y=0. Shifting the whole grid (lines + labels +
// blocks) down by this same constant keeps every label aligned with its own line, just lower.
const TOP_PAD_PX = 12;
const TOTAL_HEIGHT_PX = TOTAL_SLOTS * SLOT_PX + TOP_PAD_PX;
const GRID_BG = "linear-gradient(to bottom, #e2e8f0 1px, transparent 1px)";
const GRID_BG_POSITION = `0 ${TOP_PAD_PX}px`;
const CARD_VIEWPORT_PX = 560;

// A meeting's block in "מתוכנן" takes its status color, so a past meeting still "נקבעה" (or a
// cancelled one) stands out at a glance. Light shades of each status's color in MEETING_STATUS_OPTIONS;
// "נדחתה" is a deeper blue than a plain event's. An unknown (imported free-text) status = gray.
const MEETING_STATUS_COLORS = {
  scheduled:          { bg: "bg-orange-100", border: "border-orange-300" },
  completed:          { bg: "bg-green-100", border: "border-green-300" },
  cancelled:          { bg: "bg-red-100", border: "border-red-300" },
  cancelled_reviewed: { bg: "bg-rose-100", border: "border-rose-300" },
  postponed:          { bg: "bg-blue-200", border: "border-blue-400" },
  other:              { bg: "bg-slate-100", border: "border-slate-300" },
};
const PLAIN_EVENT_COLORS = { bg: "bg-blue-100", border: "border-blue-300" };
// From this length a block's text is twice as big (10px → 20px): a 30-minute block is 44px high.
const LARGE_TEXT_MIN_MINUTES = 30;

function kindMeta(it) {
  if (it.kind === "call" || it.kind === "offline") {
    return { bg: "bg-purple-100", border: "border-purple-300", fallback: it.kind === "call" ? "שיחה" : "עבודה עצמאית" };
  }
  if (it.kind === "office") return { bg: "bg-cyan-100", border: "border-cyan-300", fallback: "עבודה כללית" };
  if (it.meetingStatus !== undefined && it.meetingStatus !== null) {
    return { ...(MEETING_STATUS_COLORS[it.meetingStatus] || MEETING_STATUS_COLORS.other), fallback: "פגישה" };
  }
  if (it.kind === "meeting") return { ...MEETING_STATUS_COLORS.other, fallback: "פגישה" };
  return { ...PLAIN_EVENT_COLORS, fallback: "תפוס" };
}

function PhoneIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" className="w-[1em] h-[1em] flex-shrink-0">
      <path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z" />
    </svg>
  );
}

function Swatch({ cls }) {
  return <span aria-hidden="true" className={`w-3 h-3 rounded border ${cls}`} />;
}

// The colors' key — shared by ניהול → ביצועים and אזור אישי → ראשי.
// `stacked` = two titled columns, one entry per line (the personal calendar's "?" popover);
// otherwise one wrapping line (ניהול → ביצועים).
export function PerformanceLegend({ className = "", stacked = false }) {
  const statuses = ["scheduled", "completed", "cancelled", "cancelled_reviewed", "postponed", "other"];
  const planned = [
    ...statuses.map(st => (
      <span key={st} className="flex items-center gap-1.5">
        <Swatch cls={`${MEETING_STATUS_COLORS[st].bg} ${MEETING_STATUS_COLORS[st].border}`} /> פגישה {getStatusDisplay(st).label}
      </span>
    )),
    <span key="event" className="flex items-center gap-1.5"><Swatch cls={`${PLAIN_EVENT_COLORS.bg} ${PLAIN_EVENT_COLORS.border}`} /> אירוע ביומן</span>,
  ];
  const actual = [
    <span key="call" className="flex items-center gap-1.5"><Swatch cls="bg-purple-100 border-purple-300" /> <PhoneIcon /> שיחה / עבודה עצמאית</span>,
    <span key="office" className="flex items-center gap-1.5"><Swatch cls="bg-cyan-100 border-cyan-300" /> עבודה כללית</span>,
  ];
  if (stacked) {
    return (
      <div className={`flex gap-6 text-xs text-black ${className}`}>
        <div className="flex flex-col gap-1.5">
          <span className="font-semibold">מתוכנן</span>
          {planned}
        </div>
        <div className="flex flex-col gap-1.5">
          <span className="font-semibold">בפועל</span>
          {actual}
        </div>
      </div>
    );
  }
  return (
    <div className={`flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-black ${className}`}>
      <span className="font-medium">מתוכנן:</span>
      {planned}
      <span className="font-medium ms-2">בפועל:</span>
      {actual}
    </div>
  );
}

function formatDurationHM(totalMinutes) {
  const rounded = Math.round(totalMinutes || 0);
  const h = Math.floor(rounded / 60);
  const m = rounded % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

// Clips items to the ruler window, clusters overlapping ones, and assigns each a lane
// (side-by-side column) within its cluster — same idea as dayScheduleUtils' lane
// assignment, but producing absolute top/height/left/width instead of flex-grow segments,
// since blocks here are positioned against a shared fixed-height time axis.
function layoutBlocks(items) {
  const clipped = (items || [])
    .map(it => ({ ...it, s: Math.max(toMinutes(it.startHM), RULER_START_MIN), e: Math.min(toMinutes(it.endHM), RULER_END_MIN) }))
    .filter(it => it.e > it.s)
    .sort((a, b) => a.s - b.s || a.e - b.e);

  const clusters = [];
  let cur = null;
  for (const it of clipped) {
    if (!cur || it.s >= cur.end) { cur = { end: it.e, items: [it] }; clusters.push(cur); }
    else { cur.items.push(it); cur.end = Math.max(cur.end, it.e); }
  }

  const out = [];
  for (const c of clusters) {
    const laneEnds = [];
    const laneOf = [];
    for (const it of c.items) {
      let placed = false;
      for (let i = 0; i < laneEnds.length; i++) {
        if (laneEnds[i] <= it.s) { laneEnds[i] = it.e; laneOf.push(i); placed = true; break; }
      }
      if (!placed) { laneEnds.push(it.e); laneOf.push(laneEnds.length - 1); }
    }
    const laneCount = laneEnds.length;
    c.items.forEach((it, idx) => {
      out.push({
        ...it,
        topPx: ((it.s - RULER_START_MIN) / SLOT_MIN) * SLOT_PX,
        heightPx: Math.max(((it.e - it.s) / SLOT_MIN) * SLOT_PX, MIN_BLOCK_PX),
        leftPct: (laneOf[idx] / laneCount) * 100,
        widthPct: (1 / laneCount) * 100,
      });
    });
  }
  return out;
}

// Each minute of the day is counted ONCE (decided 2026-12-18): a call first, then independent work
// on a meeting, then "עבודה כללית" — e.g. general work 10:00–11:00 with a call 10:05–10:20 counts
// 15 min of calls + 45 of general work. Offline entries are already cut around their OWN meeting's
// calls (backend offline_work_split); this also removes calls of other meetings/numbers, overlapping
// entries of two meetings, and general work. The blocks are drawn as reported; only the sums change.
function toIntervals(items) {
  return (items || [])
    .map(it => [Math.max(toMinutes(it.startHM), RULER_START_MIN), Math.min(toMinutes(it.endHM), RULER_END_MIN)])
    .filter(([s, e]) => e > s);
}
function union(intervals) {
  const out = [];
  for (const [s, e] of [...intervals].sort((a, b) => a[0] - b[0])) {
    const last = out[out.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else out.push([s, e]);
  }
  return out;
}
function subtract(intervals, taken) {
  let rest = intervals;
  for (const [ts, te] of taken) {
    rest = rest.flatMap(([s, e]) => (te <= s || ts >= e ? [[s, e]] : [[s, ts], [te, e]].filter(([a, b]) => b > a)));
  }
  return rest;
}
const length = intervals => intervals.reduce((sum, [s, e]) => sum + (e - s), 0);

export function countedMinutes(actualItems) {
  const of = kind => union(toIntervals((actualItems || []).filter(it => it.kind === kind)));
  const calls = of("call");
  const offline = subtract(of("offline"), calls);
  const office = subtract(subtract(of("office"), calls), offline);
  return { call: length(calls), offline: length(offline), office: length(office) };
}

function RulerColumn() {
  const labels = [];
  for (let m = RULER_START_MIN; m <= RULER_END_MIN; m += SLOT_MIN) labels.push(m);
  return (
    <div className="relative flex-shrink-0" style={{ width: RULER_WIDTH_PX, height: TOTAL_HEIGHT_PX, backgroundImage: GRID_BG, backgroundSize: `100% ${SLOT_PX}px`, backgroundPosition: GRID_BG_POSITION }}>
      {labels.map(m => (
        <span key={m} className="absolute right-1 text-[12px] text-black leading-none" style={{ top: TOP_PAD_PX + ((m - RULER_START_MIN) / SLOT_MIN) * SLOT_PX - 5 }}>
          {fromMinutes(m)}
        </span>
      ))}
    </div>
  );
}

// Offline-work blocks get a rich hover card (title line + a separately-scrollable full note)
// instead of a plain native `title` tooltip, since a note can be much longer than a native
// tooltip can display legibly. Rendered via a portal so it isn't clipped by the day-card's
// own `overflow-y-auto` scroll container.
function OfflineHoverCard({ rect, timeRangeText, notes, title }) {
  return createPortal(
    <div
      className="fixed z-[9999] bg-white rounded-lg shadow-lg border border-slate-200 p-2 text-xs"
      style={{ top: rect.bottom + 4, left: rect.left, width: 220 }}
    >
      {title && <div className="font-bold text-black mb-0.5 break-words">{title}</div>}
      <div className="font-semibold text-black mb-1">{timeRangeText}</div>
      <div className="text-black max-h-28 overflow-y-auto whitespace-pre-wrap break-words">{notes}</div>
    </div>,
    document.body,
  );
}

// Exact call length from the provider's seconds (block minutes are clipped/rounded to the ruler),
// in words: "X שניות" under a minute, "X דקות" under an hour, else "X שעות" (+ "ו-Y דקות" when Y > 0).
function formatCallDuration(totalSeconds) {
  const s = Math.max(0, Math.round(totalSeconds || 0));
  const unit = (n, one, many) => (n === 1 ? one : `${n} ${many}`);
  if (s < 60) return unit(s, "שנייה", "שניות");
  const m = Math.floor((s % 3600) / 60);
  if (s < 3600) return unit(m, "דקה", "דקות");
  const hoursText = unit(Math.floor(s / 3600), "שעה", "שעות");
  if (m === 0) return hoursText;
  return m === 1 ? `${hoursText} ודקה` : `${hoursText} ו-${m} דקות`;
}

const CALL_CARD_WIDTH_PX = 260;

// Call blocks get a two-column label/value card (contact, role, school, times) — the block
// itself only has room for the contact's name. Portal + fixed position for the same
// clipping reason as OfflineHoverCard; kept inside the viewport horizontally and flipped
// above the block when it would run off the bottom.
function CallHoverCard({ rect, call, startHM, endHM }) {
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - CALL_CARD_WIDTH_PX - 8));
  const flip = rect.bottom + 170 > window.innerHeight;
  const pos = flip ? { bottom: window.innerHeight - rect.top + 4 } : { top: rect.bottom + 4 };
  const rows = [
    ["איש קשר", call.contactName || "לא מזוהה"],
    ["תפקיד", call.contactRole || "—"],
    ["מוסד", call.schoolName || "—"],
  ];
  return createPortal(
    <div
      dir="rtl"
      role="tooltip"
      className="fixed z-[9999] bg-white rounded-lg shadow-lg border border-slate-200 p-2 text-xs"
      style={{ ...pos, left, width: CALL_CARD_WIDTH_PX }}
    >
      <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <span className="text-slate-500">{label}:</span>
            <span className="text-black break-words">{value}</span>
          </div>
        ))}
        <span className="text-slate-500">שעות:</span>
        <span className="text-black"><span dir="ltr">{startHM}–{endHM}</span></span>
        <span className="text-slate-500">זמן כולל:</span>
        <span className="text-black font-semibold">{formatCallDuration(call.durationSeconds)}</span>
      </div>
    </div>,
    document.body,
  );
}

// Pixel offset inside the grid → the half-hour slot it falls in ("HH:MM"), or null outside the ruler.
function slotAt(offsetY) {
  const minute = RULER_START_MIN + Math.floor((offsetY - TOP_PAD_PX) / SLOT_PX) * SLOT_MIN;
  return minute >= RULER_START_MIN && minute < RULER_END_MIN ? fromMinutes(minute) : null;
}

function TimeColumn({ items, isPlanned, onSlotDoubleClick, onItemDoubleClick }) {
  const laidOut = layoutBlocks(items);
  const [hover, setHover] = useState(null); // { id, rect, timeRangeText, notes } | { id, rect, call, startHM, endHM }

  // The card is placed from the block's rect at hover time — any scroll (the day card's grid,
  // the week strip, the page) would leave it floating away from its block, so hide it instead.
  useEffect(() => {
    if (!hover) return;
    const hide = () => setHover(null);
    window.addEventListener("scroll", hide, true);
    return () => window.removeEventListener("scroll", hide, true);
  }, [hover]);

  return (
    <div className={`relative flex-1 min-w-0 ${onSlotDoubleClick ? "cursor-cell" : ""}`}
      onDoubleClick={onSlotDoubleClick ? e => {
        const hm = slotAt(e.clientY - e.currentTarget.getBoundingClientRect().top);
        if (hm) onSlotDoubleClick(hm);
      } : undefined}
      style={{ height: TOTAL_HEIGHT_PX, backgroundImage: GRID_BG, backgroundSize: `100% ${SLOT_PX}px`, backgroundPosition: GRID_BG_POSITION }}>
      {laidOut.map(it => {
        const meta = kindMeta(it);
        const timeRangeText = `משעה ${fromMinutes(it.s)} עד שעה ${fromMinutes(it.e)}, סה"כ ${formatDurationHM(it.e - it.s)}`;
        const isOffline = it.kind === "offline";
        const isOffice = it.kind === "office";
        const isCall = it.kind === "call" && !!it.call;
        const hasCard = isOffline || isOffice || isCall;
        const editable = !!onItemDoubleClick && it.editable !== false;
        const statusText = it.meetingStatus ? ` (${getStatusDisplay(it.meetingStatus).label})` : "";
        const titleText = isPlanned ? `${it.subject || meta.fallback}${statusText} - ${timeRangeText}` : timeRangeText;
        const largeText = it.e - it.s >= LARGE_TEXT_MIN_MINUTES;
        const showCard = (e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          setHover(isCall
            ? { id: it.id, rect, call: it.call, startHM: it.startHM, endHM: it.endHM }
            : isOffice
              ? { id: it.id, rect, timeRangeText, title: it.subject || meta.fallback, notes: it.details || "" }
              : { id: it.id, rect, timeRangeText, notes: it.subject || meta.fallback });
        };
        return (
          <div
            key={it.id}
            title={hasCard ? undefined : (it.hint ? `${titleText}
${it.hint}` : titleText)}
            onMouseEnter={hasCard ? showCard : undefined}
            onMouseLeave={hasCard ? () => setHover(null) : undefined}
            onDoubleClick={editable ? e => { e.stopPropagation(); setHover(null); onItemDoubleClick(it); } : e => e.stopPropagation()}
            className={`absolute flex items-center rounded px-1 overflow-hidden border ${meta.bg} ${meta.border} ${editable ? "cursor-pointer hover:brightness-95" : ""}`}
            style={{ top: TOP_PAD_PX + it.topPx, height: Math.max(it.heightPx - 1, MIN_BLOCK_PX), left: `${it.leftPct}%`, width: `calc(${it.widthPct}% - 2px)` }}
          >
            <div className={`${largeText ? "text-[20px]" : "text-[10px]"} text-black leading-tight whitespace-nowrap overflow-hidden text-ellipsis flex items-center gap-1 min-w-0`}>
              {isCall && <PhoneIcon />}
              <span className="overflow-hidden text-ellipsis">{it.subject || meta.fallback}</span>
            </div>
          </div>
        );
      })}
      {hover && (hover.call
        ? <CallHoverCard rect={hover.rect} call={hover.call} startHM={hover.startHM} endHM={hover.endHM} />
        : <OfflineHoverCard rect={hover.rect} timeRangeText={hover.timeRangeText} notes={hover.notes} title={hover.title} />)}
    </div>
  );
}

// onSlotDoubleClick(hm, column) — double-click on a free time, column "planned" | "actual"
// (אזור אישי → ראשי adds an event there);
// onItemDoubleClick(item) — double-click on a block whose `editable` isn't false. Without them (ביצועים)
// the card is read-only, exactly as before.
// `columnDivider`: a thin line between "מתוכנן" and "בפועל" (the personal calendar).
export function PerformanceDayCard({ dayLabel, plannedItems, actualItems, plannedFailed, width = 300, height = CARD_VIEWPORT_PX, onSlotDoubleClick, onItemDoubleClick, columnDivider = false }) {
  const { call: callMinutes, offline: offlineMinutes, office: officeMinutes } = countedMinutes(actualItems);
  const divider = columnDivider && <div aria-hidden="true" className="w-px shrink-0 self-stretch bg-slate-300" />;

  return (
    <div className="glass-card rounded-xl p-3 flex-shrink-0 flex flex-col" style={{ width, height }}>
      {/* Date + column-name header stays pinned at the top while the grid below scrolls. */}
      <div className="flex-shrink-0 bg-white">
        <h2 className="text-sm font-bold text-black mb-2 text-center">{dayLabel}</h2>
        <div className="flex gap-1 mb-1">
          <div style={{ width: RULER_WIDTH_PX }} aria-hidden="true" />
          <p className="flex-1 text-xs font-medium text-black text-center">מתוכנן</p>
          {columnDivider && <div aria-hidden="true" className="w-px shrink-0" />}
          <p className="flex-1 text-xs font-medium text-black text-center">בפועל</p>
        </div>
      </div>

      {/* Only this middle section scrolls — the header above and the summary below stay put. */}
      <div className="flex-1 min-h-0 overflow-y-auto">
        <div className="flex gap-1">
          <RulerColumn />
          {plannedFailed ? (
            <div className="flex-1 flex items-center justify-center text-xs text-black text-center" style={{ height: TOTAL_HEIGHT_PX }}>
              לא ניתן<br />לבדוק
            </div>
          ) : (
            <TimeColumn items={plannedItems} isPlanned onSlotDoubleClick={onSlotDoubleClick && (hm => onSlotDoubleClick(hm, "planned"))} onItemDoubleClick={onItemDoubleClick} />
          )}
          {divider}
          <TimeColumn items={actualItems} onSlotDoubleClick={onSlotDoubleClick && (hm => onSlotDoubleClick(hm, "actual"))} onItemDoubleClick={onItemDoubleClick} />
        </div>
      </div>

      <div className="flex-shrink-0 bg-white mt-2 pt-2 border-t border-slate-100 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 text-xs">
        <span className="text-black">זמן שיחות:</span>
        <span className="font-medium text-black" dir="ltr">{formatDurationHM(callMinutes)}</span>
        <span className="text-black">זמן עבודה אופליין:</span>
        <span className="font-medium text-black" dir="ltr">{formatDurationHM(offlineMinutes)}</span>
        <span className="text-black">עבודה כללית:</span>
        <span className="font-medium text-black" dir="ltr">{formatDurationHM(officeMinutes)}</span>
        <span className="text-black font-semibold">סה״כ:</span>
        <span className="font-semibold text-black" dir="ltr">{formatDurationHM(callMinutes + offlineMinutes + officeMinutes)}</span>
      </div>
    </div>
  );
}
