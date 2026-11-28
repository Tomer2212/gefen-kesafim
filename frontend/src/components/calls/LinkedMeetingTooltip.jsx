import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  MEETING_SERVICE_TYPE_OPTIONS, MEETING_TYPE_OPTIONS, formatActualDuration, formatMeetingDate,
  getStatusDisplay, sumOfflineSeconds,
} from "../meetings/constants";

const STAGE_SCOPE_LABELS = { tichon: "תיכון", chativa: "חט\"ב", both: "שניהם" };
const TH = "py-2 px-2 text-xs font-semibold text-slate-600 whitespace-nowrap";
const TD = "py-2 px-2 text-sm text-slate-700 whitespace-nowrap";

function labelOf(options, value) {
  return options.find(o => o.value === value)?.label || value || "—";
}

// The meeting a call counts in, shown as one read-only row of the meetings table (same column
// order, without the action columns). Portal + position: fixed like MeetingRow's
// ScheduleTooltip, so the calls table's scroll container doesn't clip it; hidden on scroll.
// Measured before it shows: opens above the anchor when the bottom rows leave no room below,
// and is kept inside the window's width.
export default function LinkedMeetingTooltip({ meeting, anchorRef, id }) {
  const tooltipRef = useRef(null);
  const [pos, setPos] = useState(null);

  useLayoutEffect(() => {
    if (!anchorRef?.current) { setPos(null); return; }
    const rect = anchorRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 4, left: Math.max(8, rect.left - 8), measured: false });
  }, [anchorRef]);

  useLayoutEffect(() => {
    if (!pos || pos.measured || !tooltipRef.current || !anchorRef?.current) return;
    const anchor = anchorRef.current.getBoundingClientRect();
    const { width, height } = tooltipRef.current.getBoundingClientRect();
    const fitsBelow = anchor.bottom + 4 + height <= window.innerHeight - 8;
    const top = fitsBelow || anchor.top - 4 - height < 8 ? anchor.bottom + 4 : anchor.top - 4 - height;
    const left = Math.max(8, Math.min(pos.left, window.innerWidth - width - 8));
    setPos({ top, left, measured: true });
  }, [pos, anchorRef]);

  useEffect(() => {
    if (!pos) return;
    const hide = () => setPos(null);
    window.addEventListener("scroll", hide, { capture: true, passive: true });
    return () => window.removeEventListener("scroll", hide, { capture: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [!!pos]);

  if (!pos) return null;
  const status = getStatusDisplay(meeting.status);
  const callsSeconds = meeting.calls_duration_seconds || 0;
  const offlineSeconds = sumOfflineSeconds(meeting.offline_work_entries);
  const advisors = meeting.advisor_names?.length ? meeting.advisor_names.join(", ") : (meeting.advisor_name_text || "—");
  const participants = (meeting.participants || [])
    .map(p => [p.name, p.label && `(${p.label})`].filter(Boolean).join(" "))
    .filter(Boolean).join(", ") || "—";

  return createPortal(
    <div ref={tooltipRef} id={id} role="tooltip" dir="rtl"
      className="fixed z-[9999] bg-slate-100 border-2 border-slate-900 rounded-lg shadow-xl p-3 pointer-events-none overflow-hidden"
      style={{ top: pos.top, left: pos.left, maxWidth: "calc(100vw - 16px)", visibility: pos.measured ? "visible" : "hidden" }}>
      <p className="text-xs font-semibold text-slate-600 mb-2">פרטי הפגישה שהשיחה משויכת אליה</p>
      <table className="text-right border-collapse">
        <thead>
          <tr className="border-b border-slate-300 bg-slate-200/70">
            <th scope="col" rowSpan={2} className={TH}>תאריך</th>
            <th scope="col" rowSpan={2} className={TH}>סטטוס</th>
            <th scope="col" rowSpan={2} className={TH}>שם מוסד</th>
            <th scope="col" rowSpan={2} className={TH}>התחלה</th>
            <th scope="col" rowSpan={2} className={TH}>סיום</th>
            <th scope="col" rowSpan={2} className={TH}>יועץ מבצע</th>
            <th scope="col" rowSpan={2} className={TH}>משתתפים</th>
            <th scope="col" rowSpan={2} className={TH}>מיקום</th>
            <th scope="col" rowSpan={2} className={TH}>סוג</th>
            <th scope="col" colSpan={4} className={`${TH} text-center border-b border-slate-300`}>בפועל</th>
          </tr>
          <tr className="border-b border-slate-300 bg-slate-200/70">
            <th scope="col" className={`${TH} text-center`}>תחילת שיחה</th>
            <th scope="col" className={`${TH} text-center`}>משך שיחות</th>
            <th scope="col" className={`${TH} text-center`}>משך אופליין</th>
            <th scope="col" className={`${TH} text-center`}>סה"כ שהושקע</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className={TD}>{formatMeetingDate(meeting.meeting_date)}</td>
            <td className={TD}>
              <span className="inline-flex items-center gap-1.5 text-xs font-medium px-2 py-0.5 rounded-full"
                style={{ color: status.color, background: status.bg }}>
                <span className="w-1.5 h-1.5 rounded-full" style={{ background: status.dot }} aria-hidden="true" />
                {status.label}
              </span>
            </td>
            <td className={TD}>{meeting.school_name || "—"}</td>
            <td className={TD} dir="ltr">{meeting.start_time?.slice(0, 5) || "—"}</td>
            <td className={TD} dir="ltr">{meeting.end_time?.slice(0, 5) || "—"}</td>
            <td className={TD}>{advisors}</td>
            <td className={`${TD} whitespace-normal`} style={{ minWidth: 140 }}>
              {STAGE_SCOPE_LABELS[meeting.stage_scope] && (
                <span className="block text-[10px] text-blue-700 mb-0.5">{STAGE_SCOPE_LABELS[meeting.stage_scope]}</span>
              )}
              {participants}
            </td>
            <td className={TD}>{labelOf(MEETING_TYPE_OPTIONS, meeting.meeting_type)}</td>
            <td className={TD}>{labelOf(MEETING_SERVICE_TYPE_OPTIONS, meeting.meeting_service_type)}</td>
            <td className={`${TD} text-center`} dir="ltr">{meeting.calls_start_time || "—"}</td>
            <td className={`${TD} text-center`} dir="ltr">{formatActualDuration(callsSeconds)}</td>
            <td className={`${TD} text-center`} dir="ltr">{formatActualDuration(offlineSeconds)}</td>
            <td className={`${TD} text-center font-semibold text-slate-800`} dir="ltr">{formatActualDuration(callsSeconds + offlineSeconds)}</td>
          </tr>
        </tbody>
      </table>
      {meeting.via_mirror && (
        <p className="text-xs text-slate-500 mt-2">
          השיחה שויכה לפגישה דרך הרישום של {meeting.mirror_advisor_name || "הצד השני בשיחה"}.
        </p>
      )}
    </div>,
    document.body,
  );
}
