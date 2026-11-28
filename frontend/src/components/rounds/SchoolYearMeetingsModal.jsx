import { Fragment, useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { formatDateDMY, MEETING_SERVICE_TYPE_LABELS } from "../tasks/taskShared";
import { STATUS_LABELS } from "../../constants/meetingRules";
import { formatActualDuration, getStatusDisplay, MEETING_TYPE_OPTIONS, sumOfflineSeconds } from "../meetings/constants";
import { schoolTitle } from "./roundsShared";

// "פגישות השנה" — the school's meetings of the year, from the round setup's "כמה פגישות" step, so
// the manager can see what the school already had before deciding on a number or a question.
// Looks like the meetings tables (MeetingsTable) but is read only, except a past meeting still
// "נקבעה": its status can be set under its row through the overdue alerts' PATCH (activity log +
// Outlook as usual) — the meeting itself changes, for everyone. The round's question about a
// meeting, if any (renderQuestion), is shown under its row too.
// parts = the plan-preview row's parts: which meetings were counted before the round (held.counted_ids)
// and why the others weren't (held.not_counted_reasons, meeting_rules.not_counted_reason).
// The questions window ("בעיות" column) is this same table narrowed to the asked meetings: onlyIds
// (fixed when the window opens, so an answered meeting stays with its new "בסבב" text), heading,
// intro, and extra = questions that aren't about one meeting (shown above the table).

const FIX_STATUSES = [["completed", "בוצעה"], ["cancelled", "בוטלה"], ["postponed", "נדחתה"]];
const PART_MEETING_TYPES = { gefen: ["gefen", "gefen_current"], current: ["current", "gefen_current"], district: ["district"], takuma: ["takuma"] };
const LOCATION_LABELS = Object.fromEntries(MEETING_TYPE_OPTIONS.map(o => [o.value, o.label]));

export function todayIso() {
  return new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Jerusalem" });
}

function notCountedText(reason) {
  if (!reason) return "לא נספרה";
  if (reason.kind === "decided") return "לא נספרה — עניתם שלא לספור אותה";
  if (reason.kind === "short") {
    return `לא נספרה — קצרה מ־${reason.need} דקות (${reason.minutes} דק׳ ${reason.length_by === "actual" ? "בפועל" : "ברישום"})`;
  }
  return `לא נספרה — סטטוס "${STATUS_LABELS[reason.status] || getStatusDisplay(reason.status).label}"`;
}

const TH = "py-3 px-2 text-xs font-semibold text-slate-500 text-right whitespace-nowrap";
const TD = "py-2.5 px-2 text-sm text-slate-700 align-top";

export default function SchoolYearMeetingsModal({ school, academicYear, startDate, onChanged, onClose, renderQuestion,
  onlyIds = null, heading, intro, extra }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [meetings, setMeetings] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [reload, setReload] = useState(0);
  const [busyId, setBusyId] = useState(null);
  const [message, setMessage] = useState("");
  const today = todayIso();
  const shown = meetings && onlyIds ? meetings.filter(m => onlyIds.includes(m.id)) : meetings;

  useEffect(() => {
    let stale = false;
    setLoadError(false);
    if (onlyIds && !onlyIds.length) return undefined; // only questions that aren't about one meeting — no table
    axios.get(`/schools/${school.school_id}/meetings`, { params: { academic_year: academicYear } })
      .then(r => { if (!stale) setMeetings((r.data || []).slice().sort((a, b) => (a.meeting_date || "").localeCompare(b.meeting_date || ""))); })
      .catch(() => { if (!stale) setLoadError(true); });
    return () => { stale = true; };
  }, [school.school_id, academicYear, reload]);

  const parts = school.parts || {};
  const counted = new Set(Object.values(parts).flatMap(p => p.held?.counted_ids || []));
  const asked = new Set(Object.values(parts).flatMap(p => (p.questions || []).map(q => q.id)));
  const reasons = Object.assign({}, ...Object.values(parts).map(p => p.held?.not_counted_reasons || {}));
  const roundTypes = new Set(Object.keys(parts).flatMap(part => PART_MEETING_TYPES[part] || []));

  function roundNote(m) {
    const d = (m.meeting_date || "").slice(0, 10);
    if (!d) return "אין תאריך";
    if (asked.has(m.id)) return "מחכה לתשובה שלך (מתחת לשורה)";
    if (d >= startDate) return "בתאריכי הסבב";
    if (counted.has(m.id)) return "נספרה";
    if (!roundTypes.has(m.meeting_service_type)) return "לא נספרה — סוג פגישה שהסבב לא מבקש";
    return notCountedText(reasons[m.id]);
  }

  async function fixStatus(m, status) {
    setBusyId(m.id);
    setMessage("");
    try {
      await axios.patch(`/schools/meetings/overdue-status/${m.id}`, { status });
      setMessage(`הפגישה מ־${formatDateDMY(m.meeting_date)} עודכנה ל"${Object.fromEntries(FIX_STATUSES)[status]}".`);
      onChanged?.();
    } catch (e) {
      setMessage(e.response?.data?.detail?.code === "already_updated"
        ? "מישהו כבר עדכן את הפגישה הזו. הרשימה נטענה מחדש."
        : "העדכון לא נשמר. נסו שוב.");
    } finally {
      setBusyId(null);
      setReload(n => n + 1);
    }
  }

  const colCount = 14;

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="year-meetings-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-[min(96vw,1500px)] flex flex-col max-h-[90vh] text-sm">
        <div className="flex items-start justify-between gap-3 px-6 py-4 border-b border-slate-100">
          <div>
            <h2 id="year-meetings-title" className="text-base font-bold text-slate-800">{heading || "פגישות השנה"} — {school.school_name}</h2>
            <p className="text-slate-600">{schoolTitle(school)} · {academicYear}</p>
          </div>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-500 hover:text-slate-700 text-xl leading-none">×</button>
        </div>

        <div className="px-6 py-4 overflow-y-auto flex flex-col gap-3 min-h-0">
          {intro ? <p className="text-slate-700">{intro}</p> : <p className="text-slate-700">
            כל הפגישות של בית הספר בשנה הזו (לצפייה). בעמודה "בסבב" כתוב אם הפגישה נחשבה כפגישה שכבר התקיימה לפני הסבב, ואם לא — למה.
            פגישה שהתאריך שלה עבר והיא עדיין "נקבעה" אפשר לעדכן מתחת לשורה שלה, והעדכון נשמר בפגישה עצמה.
          </p>}
          {extra}
          {message && <p role="status" className="bg-blue-50 text-blue-900 rounded-lg px-3 py-2">{message}</p>}
          {loadError && <p role="alert" className="text-red-600">טעינת הפגישות נכשלה. <button type="button" className="underline" onClick={() => setReload(n => n + 1)}>לנסות שוב</button></p>}
          {!meetings && !loadError && (!onlyIds || onlyIds.length > 0) && <p role="status" aria-label="טוען פגישות" className="text-slate-500">טוען...</p>}
          {shown && shown.length === 0 && (!onlyIds || onlyIds.length > 0) && <p className="text-slate-600">{onlyIds ? "הפגישות שנשאלתם עליהן כבר לא ברשימת הפגישות של בית הספר." : "אין פגישות בשנה הזו."}</p>}
          {shown && shown.length > 0 && (
            <div className="rounded-2xl border border-slate-200 overflow-auto">
              <table className="w-full text-right border-collapse" style={{ minWidth: "1200px" }}>
                <thead className="sticky top-0 z-10" style={{ background: "rgba(241,245,249,0.97)" }}>
                  <tr className="border-b border-slate-200 bg-slate-50/80">
                    <th scope="col" rowSpan={2} className={`${TH} pr-3`}>תאריך</th>
                    <th scope="col" rowSpan={2} className={TH}>סטטוס</th>
                    <th scope="col" rowSpan={2} className={TH}>התחלה</th>
                    <th scope="col" rowSpan={2} className={TH}>סיום</th>
                    <th scope="col" rowSpan={2} className={TH}>יועץ מבצע</th>
                    <th scope="col" rowSpan={2} className={TH}>משתתפים</th>
                    <th scope="col" rowSpan={2} className={TH}>מיקום</th>
                    <th scope="col" rowSpan={2} className={TH}>סוג</th>
                    <th scope="col" rowSpan={2} className={TH}>הערות</th>
                    <th scope="colgroup" colSpan={4} className="py-2 px-2 text-xs font-semibold text-slate-500 text-center border-b border-slate-200">בפועל</th>
                    <th scope="col" rowSpan={2} className={TH}>בסבב</th>
                  </tr>
                  <tr className="border-b border-slate-200 bg-slate-50/80">
                    {["תחילת שיחה", "משך שיחות", "משך אופליין", 'סה"כ שהושקע'].map(l => (
                      <th key={l} scope="col" className="py-1.5 px-2 text-[11px] font-semibold text-slate-500 whitespace-nowrap text-center">{l}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {shown.map(m => {
                    const d = (m.meeting_date || "").slice(0, 10);
                    const stuck = m.status === "scheduled" && d && d < today;
                    const status = getStatusDisplay(m.status);
                    const callsSeconds = m.calls_duration_seconds || 0;
                    const offlineSeconds = sumOfflineSeconds(m.offline_work_entries);
                    const question = renderQuestion?.(m.id);
                    const note = roundNote(m);
                    return (
                      <Fragment key={m.id}>
                        <tr className={`${stuck || question ? "" : "border-b border-slate-100"} hover:bg-slate-50/60`}>
                          <td className={`${TD} pr-3 whitespace-nowrap`}><bdi>{d ? formatDateDMY(d) : "—"}</bdi></td>
                          <td className={TD}>
                            <span className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium whitespace-nowrap" style={{ color: status.color, background: status.bg }}>
                              <span aria-hidden="true" className="w-1.5 h-1.5 rounded-full" style={{ background: status.dot }} />{status.label}
                            </span>
                          </td>
                          <td className={`${TD} whitespace-nowrap`} dir="ltr">{m.start_time?.slice(0, 5) || "—"}</td>
                          <td className={`${TD} whitespace-nowrap`} dir="ltr">{m.end_time?.slice(0, 5) || "—"}</td>
                          <td className={TD}>{(m.advisor_profiles || []).map(p => p.full_name || p.email).join(", ") || "—"}</td>
                          <td className={TD}>{(m.participants || []).map(p => p.name || p.email || p.label).filter(Boolean).join(", ") || "—"}</td>
                          <td className={`${TD} whitespace-nowrap`}>{LOCATION_LABELS[m.meeting_type] || "—"}</td>
                          <td className={`${TD} whitespace-nowrap`}>{MEETING_SERVICE_TYPE_LABELS[m.meeting_service_type] || "—"}</td>
                          <td className={`${TD} whitespace-nowrap`}>{m.notes_count > 0 ? <span>📝 {m.notes_count}</span> : "—"}</td>
                          <td className={`${TD} whitespace-nowrap text-center`} dir="ltr">{m.calls_start_time || "—"}</td>
                          <td className={`${TD} whitespace-nowrap text-center`} dir="ltr">{formatActualDuration(callsSeconds)}</td>
                          <td className={`${TD} whitespace-nowrap text-center`} dir="ltr">{formatActualDuration(offlineSeconds)}</td>
                          <td className={`${TD} whitespace-nowrap text-center font-semibold text-slate-800`} dir="ltr">{formatActualDuration(callsSeconds + offlineSeconds)}</td>
                          <td className={`${TD} min-w-[12rem] ${note === "נספרה" ? "text-emerald-700 font-medium" : note.startsWith("לא נספרה") ? "text-slate-800" : "text-amber-800"}`}>{note}</td>
                        </tr>
                        {(stuck || question) && (
                          <tr className="border-b border-slate-100">
                            <td colSpan={colCount} className="px-3 pb-3 pt-0">
                              <div className="flex flex-col gap-2">
                                {stuck && (
                                  <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 flex flex-wrap items-center gap-2">
                                    <span className="text-amber-900">התאריך עבר והפגישה עדיין "נקבעה". מה קרה בפגישה?</span>
                                    <span className="flex flex-wrap gap-1" role="group" aria-label={`עדכון הפגישה מ־${formatDateDMY(d)}`}>
                                      {FIX_STATUSES.map(([value, label]) => (
                                        <button key={value} type="button" disabled={busyId === m.id} onClick={() => fixStatus(m, value)}
                                          className="px-2 py-0.5 rounded border border-slate-400 bg-white hover:bg-slate-50 disabled:opacity-50">{label}</button>
                                      ))}
                                    </span>
                                  </div>
                                )}
                                {question}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="flex items-center justify-between gap-3 px-6 py-3 border-t border-slate-100">
          <a href={`/school/${school.school_id}?tab=meetings&year=${encodeURIComponent(academicYear)}`} target="_blank" rel="noopener noreferrer"
            className="text-blue-700 hover:underline">לכרטיס בית הספר, לשונית פגישות (בלשונית חדשה)</a>
          <button type="button" onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-400 hover:bg-slate-50">סגירה</button>
        </div>
      </div>
    </div>
  );
}
