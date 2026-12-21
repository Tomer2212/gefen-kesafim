import { useEffect, useState } from "react";
import { useParams, Link } from "react-router-dom";
import axios from "axios";
import logoImg from "../assets/logo.png";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { TimeInput, normalizeTimeValue } from "../components/meetings/TimeInput";
import BookingCalendar, { SelectionSummary, mergeBookingDays } from "../components/booking/BookingCalendar";

const HEBREW_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"];
const HEBREW_WEEKDAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];

function monthLabel(month) {
  const [y, m] = month.split("-");
  return `${HEBREW_MONTHS[parseInt(m, 10) - 1]} ${y}`;
}

function formatDateDDMMYYYY(iso) {
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

const CALENDAR_UNAVAILABLE_MSG = "לא ניתן היה לבדוק זמינות ביומן כרגע, נסו שוב מאוחר יותר.";

// A failed slots load. No response at all usually means the school's own connection dropped
// (main.jsx already retried it); a 4xx detail is a real answer (e.g. range already booked),
// so only the other cases get a "נסו שוב" button.
function slotsLoadError(err) {
  if (!err?.response) {
    return { message: "נראה שיש בעיה בחיבור לאינטרנט. בדקו את החיבור ולחצו \"נסו שוב\".", retryable: true };
  }
  const detail = err.response.data?.detail;
  if (typeof detail === "string" && err.response.status < 500) return { message: detail, retryable: false };
  return { message: "אירעה שגיאה בטעינת המשבצות הפנויות.", retryable: true };
}

// A failed booking. Only the server's own text answer is shown as is: a dropped connection
// means we don't know whether the meeting was booked, and a non-text detail must never reach
// the screen (React can't render an object).
function bookingFailedMessage(err) {
  if (!err?.response) {
    return "לא הצלחנו לוודא שהפגישה נקבעה בגלל בעיה בחיבור לאינטרנט. בדקו את החיבור ורעננו את הדף כדי לראות אם הפגישה נקבעה.";
  }
  const detail = err.response.data?.detail;
  return typeof detail === "string" && detail ? detail : "אופס.. הזמן הזה כבר נתפס. נא לבחור מועד אחר.";
}

function SlotsLoadError({ message, canRetry, disabled, onRetry }) {
  return (
    <div role="alert" className="flex flex-col items-center gap-2">
      <p className="text-sm text-red-600 text-center">{message}</p>
      {canRetry && (
        <button type="button" onClick={onRetry} disabled={disabled}
          className="px-4 py-1.5 rounded-full border border-blue-200 bg-blue-50 hover:bg-blue-100 text-blue-700 text-xs font-semibold transition-colors disabled:opacity-50">
          נסו שוב
        </button>
      )}
    </div>
  );
}

// A slot picker: title on top, the calendar scrolls in the middle, and the footer (selection +
// buttons) stays fixed at the bottom so "אישור" is always in sight.
function PickerShell({ dialogRef, onKeyDown, titleId, title, footer, children }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-2 sm:p-4" dir="rtl">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={titleId}
        onKeyDown={onKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-5xl max-h-[95vh] flex flex-col overflow-hidden">
        <div className="shrink-0 px-4 sm:px-6 pt-5 pb-3 border-b border-slate-100 text-center">
          <h2 id={titleId} className="text-base font-bold text-slate-800">{title}</h2>
          <p className="text-xs text-slate-500 mt-1">בחרו יום ושעה בלוח, ואז לחצו "אישור" למטה.</p>
        </div>
        <div className="flex-1 min-h-0 overflow-y-auto px-3 sm:px-6 py-4 flex flex-col gap-3">
          {children}
        </div>
        <div className="shrink-0 max-h-[55vh] overflow-y-auto border-t border-slate-200 bg-slate-50 px-4 sm:px-6 py-3 flex flex-col gap-2 shadow-[0_-4px_12px_rgba(15,23,42,0.06)]">
          {footer}
        </div>
      </div>
    </div>
  );
}

function PickerActions({ selected, booking, bookError, onClose, onConfirm, moreOptions }) {
  return (
    <>
    {bookError && (
      <p role="alert" className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{bookError}</p>
    )}
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <SelectionSummary selected={selected} />
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={onConfirm} disabled={!selected || booking}
          className="px-7 py-2.5 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold shadow-sm transition-colors disabled:opacity-40 disabled:cursor-not-allowed">
          {booking ? "קובע..." : "אישור"}
        </button>
        {moreOptions && (
          <button type="button" onClick={moreOptions.onToggle} disabled={booking}
            aria-expanded={moreOptions.open}
            className="px-5 py-2.5 rounded-full border border-slate-300 bg-white hover:bg-slate-100 text-slate-700 text-sm font-semibold transition-colors disabled:opacity-50">
            אפשרויות נוספות
          </button>
        )}
        <button type="button" onClick={onClose} disabled={booking}
          className="px-5 py-2.5 rounded-full bg-slate-200 hover:bg-slate-300 text-slate-700 text-sm font-semibold transition-colors disabled:opacity-50">
          סגירה
        </button>
      </div>
    </div>
    </>
  );
}

function SlotPickerModal({ token, month, onClose, onBooked }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [loading, setLoading] = useState(true);
  const [days, setDays] = useState([]);
  const [error, setError] = useState("");
  const [canRetry, setCanRetry] = useState(false);
  const [booking, setBooking] = useState(false);
  const [selected, setSelected] = useState(null); // { date, slot }
  // A failed booking is shown in the fixed footer, by the buttons: the user may have scrolled
  // far down the calendar, where a message at the top of the body would go unseen.
  const [bookError, setBookError] = useState("");
  const [confirmed, setConfirmed] = useState(null); // booked details, once confirmed

  function loadDays() {
    setLoading(true);
    setError("");
    setCanRetry(false);
    return axios.get(`/public/meeting-booking/${token}/freebusy`, { params: { month } })
      .then(res => {
        setDays(res.data.days || []);
        if (!res.data.ok) { setError(CALENDAR_UNAVAILABLE_MSG); setCanRetry(true); }
      })
      .catch(err => {
        const { message, retryable } = slotsLoadError(err);
        setError(message);
        setCanRetry(retryable);
      })
      .finally(() => setLoading(false));
  }

  useEffect(() => {
    loadDays();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, month]);

  async function confirmSelection() {
    if (booking || !selected) return;
    setBooking(true);
    setError("");
    setBookError("");
    try {
      await axios.post(`/public/meeting-booking/${token}/book`, {
        month, meeting_date: selected.date, start_time: selected.slot.start_time, end_time: selected.slot.end_time,
      });
      setConfirmed(selected);
    } catch (err) {
      setSelected(null);
      // Round 9: the slot the user just tried is now taken — refresh immediately so the next
      // earliest available slot (if any) shows up right away instead of a stale/dead listing.
      // Called before setError, since loadDays clears the error on start.
      loadDays();
      setBookError(bookingFailedMessage(err));
    } finally {
      setBooking(false);
    }
  }

  function pick(choice) {
    setSelected(choice);
    setBookError("");
  }

  if (confirmed) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" dir="rtl">
        <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="slot-confirmed-title"
          onKeyDown={handleKeyDown}
          className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-3">
          <h2 id="slot-confirmed-title" className="text-base font-bold text-green-700 text-center">הפגישה נקבעה בהצלחה!</h2>
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-4 flex flex-col gap-1.5 text-sm text-slate-700">
            <p><span className="font-semibold">חודש:</span> {monthLabel(month)}</p>
            <p><span className="font-semibold">תאריך:</span> {HEBREW_WEEKDAYS[new Date(confirmed.date + "T00:00:00").getDay()]}, {formatDateDDMMYYYY(confirmed.date)}</p>
            <p><span className="font-semibold">שעה:</span> {confirmed.slot.start_time} - {confirmed.slot.end_time}</p>
          </div>
          <button type="button" onClick={() => onBooked({})}
            className="mt-2 px-6 py-2.5 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors self-center">
            סגירה
          </button>
        </div>
      </div>
    );
  }

  return (
    <PickerShell dialogRef={ref} onKeyDown={handleKeyDown} titleId="slot-picker-title"
      title={`בחירת מועד — ${monthLabel(month)}`}
      footer={
        <PickerActions selected={selected} booking={booking} bookError={bookError} onClose={onClose} onConfirm={confirmSelection} />
      }>
      {loading && <p role="status" aria-label="טוען משבצות פנויות" className="text-sm text-slate-500 text-center py-4">טוען משבצות פנויות...</p>}
      {error && <SlotsLoadError message={error} canRetry={canRetry} disabled={loading || booking} onRetry={() => loadDays()} />}

      {!loading && days.length === 0 && !error && (
        <p className="text-sm text-slate-500 text-center py-4">לא נמצאו משבצות פנויות בחודש זה.</p>
      )}

      {!loading && days.length > 0 && (
        <BookingCalendar days={mergeBookingDays(days, null)} selected={selected} onSelect={pick} disabled={booking} />
      )}
    </PickerShell>
  );
}

function RangeSlotPickerModal({ token, range, onClose, onBooked }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [loading, setLoading] = useState(true);
  const [days, setDays] = useState([]);
  const [error, setError] = useState("");
  const [canRetry, setCanRetry] = useState(false);
  const [booking, setBooking] = useState(false);
  const [selected, setSelected] = useState(null); // { date, slot }
  // A failed booking is shown in the fixed footer, by the buttons: the user may have scrolled
  // far down the calendar, where a message at the top of the body would go unseen.
  const [bookError, setBookError] = useState("");
  const [confirmed, setConfirmed] = useState(null);
  const [moreOptionsOpen, setMoreOptionsOpen] = useState(false);
  const [timeFrom, setTimeFrom] = useState("");
  const [timeTo, setTimeTo] = useState("");
  const [timeRangeError, setTimeRangeError] = useState("");
  const [activeTimeRange, setActiveTimeRange] = useState(null); // { from, to } once a re-search was applied
  // "יומן יעיל" links (backend/slot_policy.py): the regular offer stays on screen and a
  // re-search adds its own list (requestedDays) instead of replacing it. Older links keep the
  // original behavior, where a re-search replaces `days`.
  const usesSlotPolicy = range.min_free_window_minutes !== null && range.min_free_window_minutes !== undefined;
  const [requestedDays, setRequestedDays] = useState(null); // null = no re-search applied

  function loadDays(timeRange) {
    setLoading(true);
    setError("");
    setCanRetry(false);
    const params = { range_key: range.key };
    if (timeRange) { params.time_from = timeRange.from; params.time_to = timeRange.to; }
    return axios.get(`/public/meeting-booking/${token}/freebusy`, { params })
      .then(res => {
        setDays(res.data.days || []);
        setRequestedDays(res.data.requested_days ?? null);
        if (!res.data.ok) { setError(CALENDAR_UNAVAILABLE_MSG); setCanRetry(true); }
      })
      .catch(err => {
        const { message, retryable } = slotsLoadError(err);
        setError(message);
        setCanRetry(retryable);
      })
      .finally(() => setLoading(false));
  }

  function handleResearch() {
    const from = normalizeTimeValue(timeFrom);
    const to = normalizeTimeValue(timeTo);
    if (!from || !to || from >= to) {
      setTimeRangeError("יש להזין טווח שעות תקין (שעת סיום אחרי שעת התחלה)");
      return;
    }
    setTimeRangeError("");
    setSelected(null);
    setBookError("");
    setActiveTimeRange({ from, to });
    loadDays({ from, to });
  }

  useEffect(() => {
    loadDays();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, range.key]);

  async function confirmSelection() {
    if (booking || !selected) return;
    setBooking(true);
    setError("");
    setBookError("");
    try {
      await axios.post(`/public/meeting-booking/${token}/book`, {
        range_key: range.key, meeting_date: selected.date, start_time: selected.slot.start_time, end_time: selected.slot.end_time,
      });
      setConfirmed(selected);
    } catch (err) {
      setSelected(null);
      // Round 9: refresh immediately so the next earliest available slot shows up right away.
      // Preserves an active "אפשרויות נוספות" narrowed search, if one was applied.
      // Called before setError, since loadDays clears the error on start.
      loadDays(activeTimeRange);
      setBookError(bookingFailedMessage(err));
    } finally {
      setBooking(false);
    }
  }

  function pick(choice) {
    setSelected(choice);
    setBookError("");
  }

  if (confirmed) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" dir="rtl">
        <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="range-slot-confirmed-title"
          onKeyDown={handleKeyDown}
          className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-3">
          <h2 id="range-slot-confirmed-title" className="text-base font-bold text-green-700 text-center">הפגישה נקבעה בהצלחה!</h2>
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-4 flex flex-col gap-1.5 text-sm text-slate-700">
            <p><span className="font-semibold">סוג:</span> {range.label}</p>
            <p><span className="font-semibold">תאריך:</span> {HEBREW_WEEKDAYS[new Date(confirmed.date + "T00:00:00").getDay()]}, {formatDateDDMMYYYY(confirmed.date)}</p>
            <p><span className="font-semibold">שעה:</span> {confirmed.slot.start_time} - {confirmed.slot.end_time}</p>
            {range.participants?.length > 0 && (
              <p><span className="font-semibold">משתתפים:</span> {range.participants.map(p => p.name).filter(Boolean).join(", ")}</p>
            )}
          </div>
          <button type="button" onClick={() => onBooked({})}
            className="mt-2 px-6 py-2.5 rounded-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition-colors self-center">
            סגירה
          </button>
        </div>
      </div>
    );
  }

  // "יומן יעיל" + hours applied: the requested times join their dates in the same grid.
  const showsRequested = !loading && usesSlotPolicy && requestedDays && activeTimeRange;
  const calendarDays = mergeBookingDays(days, showsRequested ? requestedDays : null);

  return (
    <PickerShell dialogRef={ref} onKeyDown={handleKeyDown} titleId="range-slot-picker-title"
      title={`בחירת מועד — ${range.label}`}
      footer={
        <>
          {range.allow_time_range_search && moreOptionsOpen && (
            <div className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5">
              <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2">
              <p className="text-sm text-slate-900 pb-2">
                יכולים להיפגש רק בטווח שעות מסוים? הגדירו אותו כאן וחפשו שוב.
              </p>
              <div className="flex flex-wrap items-end gap-2">
                <div className="flex flex-col gap-1">
                  <label htmlFor="rangepicker-time-from" className="text-xs font-medium text-slate-500">משעה</label>
                  <div className="border border-slate-300 rounded-lg px-2 py-1 w-20 bg-white">
                    <TimeInput id="rangepicker-time-from" value={timeFrom} onChange={setTimeFrom} ariaLabel="משעה" />
                  </div>
                </div>
                <div className="flex flex-col gap-1">
                  <label htmlFor="rangepicker-time-to" className="text-xs font-medium text-slate-500">עד שעה</label>
                  <div className="border border-slate-300 rounded-lg px-2 py-1 w-20 bg-white">
                    <TimeInput id="rangepicker-time-to" value={timeTo} onChange={setTimeTo} ariaLabel="עד שעה" />
                  </div>
                </div>
                <button type="button" onClick={handleResearch} disabled={loading}
                  className="px-4 py-2 rounded-full bg-slate-700 hover:bg-slate-800 text-white text-sm font-semibold transition-colors disabled:opacity-50">
                  חיפוש מחדש
                </button>
              </div>
              </div>
              {timeRangeError && <p role="alert" className="text-xs text-red-600">{timeRangeError}</p>}
            </div>
          )}

          {showsRequested && (requestedDays.length === 0 ? (
            <p role="status" className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              לא נמצא מועד בטווח הזה — נסו טווח שעות רחב יותר, בחרו אחד מהמועדים המוצעים, או צרו קשר.
            </p>
          ) : (
            <p role="status" className="text-xs font-semibold text-slate-600">
              הלוח כולל גם את השעות לפי הטווח שביקשתם (<bdi>{activeTimeRange.from}–{activeTimeRange.to}</bdi>).
            </p>
          ))}

          <PickerActions selected={selected} booking={booking} bookError={bookError} onClose={onClose} onConfirm={confirmSelection}
            moreOptions={range.allow_time_range_search ? {
              open: moreOptionsOpen,
              onToggle: () => setMoreOptionsOpen(o => !o),
            } : null} />
        </>
      }>
      {loading && <p role="status" aria-label="טוען משבצות פנויות" className="text-sm text-slate-500 text-center py-4">טוען משבצות פנויות...</p>}
      {error && <SlotsLoadError message={error} canRetry={canRetry} disabled={loading || booking} onRetry={() => loadDays(activeTimeRange)} />}

      {!loading && days.length === 0 && !error && (
        <p className="text-sm text-slate-500 text-center py-4">לא נמצאו משבצות פנויות בטווח זה.</p>
      )}

      {!loading && calendarDays.length > 0 && (
        <BookingCalendar days={calendarDays} selected={selected} onSelect={pick} disabled={booking} />
      )}
    </PickerShell>
  );
}

export default function MeetingBookingPage() {
  const { token } = useParams();
  const [status, setStatus] = useState("loading"); // loading | invalid | expired | error | ready
  const [data, setData] = useState(null);
  const [pickerMonth, setPickerMonth] = useState(null);
  const [pickerRange, setPickerRange] = useState(null);

  function load() {
    axios.get(`/public/meeting-booking/${token}`)
      .then(res => { setData(res.data); setStatus("ready"); })
      .catch(err => {
        // Only the server's own answer means the link is bad; a dropped connection or a server
        // error must not tell the school to ask for a new link.
        const httpStatus = err?.response?.status;
        setStatus(httpStatus === 410 ? "expired" : httpStatus === 404 ? "invalid" : "error");
      });
  }

  useEffect(() => { load(); }, [token]);

  function handleBooked() {
    // The picker modal already showed a detailed booking confirmation before calling this —
    // just close it and refresh the underlying open-items list.
    setPickerMonth(null);
    setPickerRange(null);
    load();
  }

  return (
    <div dir="rtl" className="bg-scene min-h-screen flex items-center justify-center p-4">
      <div className="w-full max-w-lg anim-fade-up">
        <div className="glass-card rounded-3xl px-8 py-10">
          <div className="flex justify-center mb-6">
            <img src={logoImg} alt="גפן AI לוגו" className="h-20 w-auto object-contain" />
          </div>

          {status === "loading" && (
            <p className="text-sm text-slate-500 text-center" role="status" aria-label="טוען">טוען...</p>
          )}

          {status === "invalid" && (
            <p className="text-sm text-red-600 text-center" role="alert">
              קישור לא תקין. אנא פנו ליועץ שלכם לקבלת קישור חדש.
            </p>
          )}

          {status === "error" && (
            <SlotsLoadError message={"לא הצלחנו לטעון את הדף. בדקו את החיבור לאינטרנט ולחצו \"נסו שוב\"."}
              canRetry onRetry={() => { setStatus("loading"); load(); }} />
          )}

          {status === "expired" && (
            <p className="text-sm text-red-600 text-center" role="alert">
              פג תוקפו של קישור זה. אנא פנו ליועץ שלכם לקבלת קישור חדש.
            </p>
          )}

          {status === "ready" && data && data.mode === "closed" && (
            <>
              <h1 className="text-lg font-bold text-slate-800 mb-1 text-center">קביעת מועד לפגישות</h1>
              <p className="text-sm text-slate-500 mb-6 text-center">{data.school_name}</p>
              <p className="text-sm text-slate-700 text-center leading-relaxed whitespace-pre-line">{data.message}</p>
            </>
          )}

          {status === "ready" && data && data.mode === "ranges" && (
            <>
              <h1 className="text-lg font-bold text-slate-800 mb-1 text-center">קביעת מועד לפגישות</h1>
              <p className="text-sm text-slate-500 mb-6 text-center">{data.school_name}</p>

{data.ranges.every(r => r.booked || r.existing_meeting) ? (
                <p className="text-sm text-slate-500 text-center py-4">כל הפגישות הנדרשות כבר נקבעו — תודה!</p>
              ) : (
                <div className="flex flex-col gap-3">
                  {data.ranges.map(r => (
                    <div key={r.key} className="bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 flex flex-col gap-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-sm font-semibold text-slate-700">{r.label}</span>
                        {r.booked ? (
                          <span className="text-xs px-3 py-1 rounded-lg bg-green-100 text-green-700 font-semibold">✓ נקבע</span>
                        ) : r.existing_meeting ? (
                          <span className="text-xs px-3 py-1 rounded-lg bg-green-100 text-green-700 font-semibold whitespace-nowrap">
                            {/* One of several requests of a round: closed once all the meetings needed are booked. */}
                            {r.existing_meeting.not_needed ? "אין צורך לקבוע פגישה זו" : r.round_plan_request || !r.existing_meeting.meeting_date
                              ? "✓ כל הפגישות הנדרשות כבר נקבעו"
                              : `✓ כבר נקבעה פגישה בתאריך ${formatDateDDMMYYYY(r.existing_meeting.meeting_date)} בשעה ${r.existing_meeting.start_time}`}
                          </span>
                        ) : (
                          <button type="button" onClick={() => setPickerRange(r)}
                            className="text-xs px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors">
                            בחר מועד
                          </button>
                        )}
                      </div>
                      <p className="text-xs text-slate-500">
                        {r.segments?.length > 0
                          ? r.segments.map(s => `${formatDateDDMMYYYY(s.start_date)} עד ${formatDateDDMMYYYY(s.end_date)}`).join(" או ")
                          : `${formatDateDDMMYYYY(r.start_date)} עד ${formatDateDDMMYYYY(r.end_date)}`}
                      </p>
                      {!r.booked && r.existing_meeting_fyi && (
                        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
                          לתשומת לבכם: כבר קיימת פגישה מסוג זה בתאריך {formatDateDDMMYYYY(r.existing_meeting_fyi.meeting_date)} בשעה {r.existing_meeting_fyi.start_time} — מבוקשת פגישה נוספת.
                        </p>
                      )}
                      {r.advisor_names?.length > 0 && (
                        <p className="text-xs text-slate-500">
                          יועץ מבצע: {r.advisor_names.join(", ")}
                        </p>
                      )}
                      {r.participants?.length > 0 && (
                        <p className="text-xs text-slate-500">
                          משתתפים: {r.participants.map(p => p.name).filter(Boolean).join(", ")}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {status === "ready" && data && data.mode !== "ranges" && (
            <>
              <h1 className="text-lg font-bold text-slate-800 mb-1 text-center">קביעת מועד לפגישה</h1>
              <p className="text-sm text-slate-500 mb-6 text-center">
                {data.school_name}{data.advisor_name ? ` · עם ${data.advisor_name}` : ""}
              </p>

{data.open_months.length === 0 ? (
                <p className="text-sm text-slate-500 text-center py-4">כל הפגישות הנדרשות כבר נקבעו — תודה!</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {data.open_months.map(month => (
                    <div key={month} className="flex items-center justify-between gap-2 bg-slate-50 border border-slate-200 rounded-xl px-4 py-3">
                      <span className="text-sm font-medium text-slate-700">{monthLabel(month)}</span>
                      <button type="button" onClick={() => setPickerMonth(month)}
                        className="text-xs px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors">
                        בחר מועד
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {(status === "invalid" || status === "expired") && (
            <div className="text-center mt-4">
              <Link to="/contact" className="text-sm text-blue-600 hover:underline">יצירת קשר</Link>
            </div>
          )}
        </div>
      </div>

      {pickerMonth && (
        <SlotPickerModal
          token={token}
          month={pickerMonth}
          onClose={() => setPickerMonth(null)}
          onBooked={handleBooked}
        />
      )}

      {pickerRange && (
        <RangeSlotPickerModal
          token={token}
          range={pickerRange}
          onClose={() => setPickerRange(null)}
          onBooked={handleBooked}
        />
      )}
    </div>
  );
}
