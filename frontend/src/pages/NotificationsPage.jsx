import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import axios from "axios";
import { supabase } from "../lib/supabase";
import Sidebar from "../components/Sidebar";
import CancelReviewAlertsSettings from "../components/CancelReviewAlertsSettings";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { useTasks } from "../context/TasksContext";
import { useMeetingReminders } from "../context/MeetingRemindersContext";
import { useMeetingNotes } from "../context/MeetingNotesContext";
import { useRowVirtualizer } from "../hooks/useRowVirtualizer";
import { fieldLabel, formatFieldValue } from "../components/schoolFieldLabels";
import { DecisionCell } from "../components/SchoolActivityModal";
import { formatUpdateDate } from "../components/SchoolNotesModal";
import { NotificationMembershipPanel } from "../components/rounds/RoundMembershipAlerts";
import OverdueMeetingsPanel from "../components/meetings/OverdueMeetingsPanel";
import AttendanceMissingPanel from "../components/attendance/AttendanceMissingPanel";
import AdvisorPendingPanel from "../components/AdvisorPendingPanel";
import NotePreview, { noteReminderLink, noteReminderText, noteReminderTitle } from "../components/NotePreview";
import SchoolRemovedModal from "../components/SchoolRemovedModal";
import { ContactChangeMeetingsModal, previewContactChange, applyContactChangeDecisions } from "../components/meetings/ContactChangeMeetingsModal";
import { CheckFileRequestsList } from "../components/checkFileRequests/CheckFileRequestsLog";
import { ambiguousCallOptions } from "../components/calls/ambiguousCallOptions";

const NOTIF_PAGE_SIZE = 25;
const UNREAD_ONLY_KEY = "notifications_unread_only";
const NOTIF_SCROLL_THRESHOLD = 300;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function timeAgo(iso) {
  if (!iso) return "";
  const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (diff < 60) return "עכשיו";
  if (diff < 3600) return `לפני ${Math.floor(diff / 60)} דק׳`;
  if (diff < 86400) return `לפני ${Math.floor(diff / 3600)} שע׳`;
  if (diff < 604800) return `לפני ${Math.floor(diff / 86400)} ימים`;
  return new Date(iso).toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit", year: "2-digit" });
}

const TYPE_ICON = {
  update_request_submitted: "✏️",
  profile_update_request_submitted: "✏️",
  update_request_approved:  "✅",
  update_request_rejected:  "❌",
  update_request_result:    "📋",
  school_created:           "➕",
  mention:                  "💬",
  closure_mention:          "💬",
  advisor_assigned:         "🏫",
  advisor_removed:          "🚪",
  school_deleted:           "🗑️",
  meeting_reminder:         "🗓️",
  meeting_files_arrived:    "📎",
  check_files_arrived:      "📎",
  meeting_cancel_review:    "🚫",
  meeting_overdue_status:   "⏰",
  meeting_moved:            "📅",
  meeting_overdue_summary:  "📋",
  advisor_pending_daily:    "👤",
  task_send_problems:       "⚠️",
  round_school_removed:     "🚪",
  round_capacity_alert:     "⏳",
  round_meeting_reassigned: "🔁",
  round_school_returned:    "↩️",
  person_task_assigned:     "📌",
  person_task_updated:      "✏️",
  person_task_reminder:     "⏰",
  person_task_removed:      "➖",
  person_task_routing_problem: "⚠️",
  temp_access_granted:      "🔓",
  temp_access_expired:      "🔒",
  call_contact_ambiguous:   "📞",
  meeting_call_question:    "📞",
  voicenter_unknown_call:   "📞",
  voicenter_rep_unmapped:   "☎️",
  platform_usage_alert:     "📊",
  unknown_report_code:      "🔢",
  personal_note_reminder:   "📝",
  attendance_missing_daily: "🕒",
  error_report:             "🛟",
  error_resolved:           "✅",
};

// Field labels / value formatting live in components/schoolFieldLabels.js (shared with the
// school card's "תיעוד פעולות" log).
const formatValue = formatFieldValue;

// `resolution` ({decisions, reviewer, resolvedAt}) is set once the request was reviewed — adds a
// read-only "החלטה" column (same cell as the school card's "תיעוד פעולות" log).
function ProposedChangesDiff({ changes, currentValues, fieldDecisions, onDecide, resolution }) {
  if (!changes || Object.keys(changes).filter(k => k !== "_action").length === 0) return null;
  const entries = Object.entries(changes).filter(([k]) => k !== "_action");
  const hasCurrentValues = currentValues && Object.keys(currentValues).length > 0;
  const isInteractive = !resolution && !!onDecide && entries.length > 1;
  if (resolution) fieldDecisions = resolution.decisions;

  const cols = resolution
    ? (hasCurrentValues ? "grid-cols-4" : "grid-cols-3")
    : isInteractive
    ? (hasCurrentValues ? "grid-cols-[1fr_1fr_1fr_auto]" : "grid-cols-[1fr_1fr_auto]")
    : (hasCurrentValues ? "grid-cols-3" : "grid-cols-2");

  return (
    <div className="mt-3 rounded-xl overflow-hidden border border-slate-200">
      <div className={`grid ${cols} text-xs font-semibold text-slate-500 bg-slate-50 px-3 py-2 border-b border-slate-200`}>
        <span>שדה</span>
        {hasCurrentValues && <span>ערך נוכחי</span>}
        <span>ערך חדש</span>
        {isInteractive && <span />}
        {resolution && <span>החלטה</span>}
      </div>
      {entries.map(([k, v]) => {
        const decision = fieldDecisions?.[k] ?? "pending";
        const isRejected = decision === "rejected";
        const isApproved = decision === "approved";
        return (
          <div key={k}
            className={`grid ${cols} text-sm px-3 py-1.5 border-b border-slate-100 last:border-0 items-center transition-colors
              ${isRejected ? (resolution ? "bg-red-50/40" : "bg-red-50/50 opacity-50") : isApproved ? "bg-green-50/50" : ""}`}
          >
            <span className={`text-slate-500 ${isRejected ? "line-through" : ""}`}>{fieldLabel(k)}</span>
            {hasCurrentValues && (
              <span className="text-slate-400">{formatValue(currentValues[k], k)}</span>
            )}
            <span className={`text-slate-800 font-medium ${isRejected ? "line-through" : ""}`}>{formatValue(v, k)}</span>
            {resolution && (
              <span className="text-xs">
                <DecisionCell decision={decision} reviewer={resolution.reviewer} resolvedAt={resolution.resolvedAt} />
              </span>
            )}
            {isInteractive && (
              <div className="flex gap-1 justify-end">
                <button
                  onClick={() => onDecide(k, isApproved ? "pending" : "approved")}
                  aria-label="אשר שדה זה"
                  className={`w-6 h-6 rounded-full text-xs font-bold transition-colors flex items-center justify-center
                    ${isApproved ? "bg-green-500 text-white" : "bg-slate-100 text-slate-400 hover:bg-green-100 hover:text-green-600"}`}
                >✓</button>
                <button
                  onClick={() => onDecide(k, isRejected ? "pending" : "rejected")}
                  aria-label="דחה שדה זה"
                  className={`w-6 h-6 rounded-full text-xs font-bold transition-colors flex items-center justify-center
                    ${isRejected ? "bg-red-500 text-white" : "bg-slate-100 text-slate-400 hover:bg-red-100 hover:text-red-600"}`}
                >✕</button>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function RequestResultDiff({ changes, approvedFields, status }) {
  if (!changes || Object.keys(changes).filter(k => k !== "_action").length === 0) return null;
  const entries = Object.entries(changes).filter(([k]) => k !== "_action");
  const allApproved = status === "approved" && approvedFields == null;
  const allRejected = status === "rejected";
  return (
    <div className="mt-3 rounded-xl overflow-hidden border border-slate-200">
      <div className="grid grid-cols-2 text-xs font-semibold text-slate-500 bg-slate-50 px-3 py-2 border-b border-slate-200">
        <span>שדה</span>
        <span>ערך מבוקש</span>
      </div>
      {entries.map(([k, v]) => {
        const isApproved = allApproved || (approvedFields != null && approvedFields.includes(k));
        const isRejected = allRejected || (approvedFields != null && !approvedFields.includes(k));
        return (
          <div key={k} className={`grid grid-cols-2 text-sm px-3 py-1.5 border-b border-slate-100 last:border-0 items-center
            ${isApproved ? "bg-green-50" : isRejected ? "bg-red-50" : ""}`}>
            <span className="flex items-center gap-1.5 text-slate-600">
              {isApproved
                ? <span className="text-green-600 font-bold text-base leading-none">✓</span>
                : isRejected
                ? <span className="text-red-500 font-bold text-base leading-none">✕</span>
                : null}
              {fieldLabel(k)}
            </span>
            <span className={`font-medium ${isApproved ? "text-green-800" : isRejected ? "text-red-700 line-through opacity-70" : "text-slate-800"}`}>
              {formatValue(v, k)}
            </span>
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Settings modal
// ---------------------------------------------------------------------------

function PrefToggle({ label, prefKey, prefs, saving, savePrefs }) {
  const val = prefs?.[prefKey] ?? true;
  return (
    <label className="flex items-center justify-between gap-3 cursor-pointer py-1">
      <span className="text-sm text-slate-700 leading-snug">{label}</span>
      <button
        role="switch"
        aria-checked={val}
        aria-label={label}
        disabled={saving || !prefs}
        onClick={() => savePrefs({ [prefKey]: !val })}
        className={`relative flex-shrink-0 w-11 h-6 rounded-full transition-colors focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50 ${
          val ? "bg-blue-600" : "bg-slate-300"
        }`}
      >
        <span
          aria-hidden="true"
          className={`absolute top-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${
            val ? "translate-x-0.5" : "translate-x-5"
          }`}
        />
      </button>
    </label>
  );
}

function SettingsModal({ onClose, role }) {
  const [prefs, setPrefs] = useState(null);
  const [saving, setSaving] = useState(false);
  const [prefsError, setPrefsError] = useState("");
  const [syncEmail, setSyncEmail] = useState(null);
  const [accountEmail, setAccountEmail] = useState(null);
  const [savingSyncEmail, setSavingSyncEmail] = useState(false);
  const { ref, handleKeyDown } = useFocusTrap(onClose);

  useEffect(() => {
    axios.get("/schools/users/me").then(r => {
      setPrefs(r.data.notification_preferences || { meeting_reminder: true, meeting_reminder_minutes: 10 });
    }).catch(() => {});
    axios.get("/calendar/sync-email").then(r => {
      setAccountEmail(r.data.email || "");
      setSyncEmail(r.data.calendar_sync_email || "");
    }).catch(() => {});
  }, []);

  async function savePrefs(patch) {
    const before = prefs;
    setPrefs(prev => ({ ...prev, ...patch }));
    setSaving(true);
    setPrefsError("");
    try {
      const res = await axios.patch("/schools/users/me/notification-preferences", patch);
      if (res.data?.notification_preferences) setPrefs(res.data.notification_preferences);
    } catch {
      // Not saved — the toggle goes back, so it never shows a choice the server doesn't have.
      setPrefs(before);
      setPrefsError("השינוי לא נשמר — נסו שוב.");
    } finally {
      setSaving(false);
    }
  }

  async function saveSyncEmail() {
    setSavingSyncEmail(true);
    try {
      await axios.patch("/calendar/sync-email", { calendar_sync_email: syncEmail || null });
    } catch {
      // non-fatal
    } finally {
      setSavingSyncEmail(false);
    }
  }

  const notifRows = role === "owner"
    ? [
        { label: "יועץ הגיש בקשה לעדכון פרטי בית ספר",   prefKey: "notify_update_request_submitted" },
        { label: "מנהל אישר או דחה בקשת עדכון",           prefKey: "notify_update_request_result" },
        { label: "בית ספר חדש נוסף על ידי יועץ או מנהל", prefKey: "notify_school_created" },
        { label: "בית ספר נמחק על ידי מנהל או יועץ",      prefKey: "notify_school_deleted" },
        { label: "תפקיד של משתמש בצוות שונה",              prefKey: "notify_role_changed" },
        { label: "תויגתי בהערת פגישה",                     prefKey: "notify_mention" },
        { label: "תויגתי בהערת סגירת שנה",                 prefKey: "notify_closure_mention" },
        { label: "שיחה עם מספר ששמור אצל כמה אנשי קשר וממתינה לשיוך", prefKey: "notify_call_contact_ambiguous" },
        { label: "שיחה ממספר לא מוכר שלי הממתינה לשיוך לבית ספר", prefKey: "notify_voicenter_unknown_call" },
        { label: "שיחה ממספר ארגוני שאינו משויך לאף משתמש", prefKey: "notify_voicenter_rep_unmapped" },
        { label: "בסבב פגישות שיצרתי חסר ליועצים זמן לפגישות", prefKey: "notify_round_capacity" },
      ]
    : role === "manager"
    ? [
        { label: "יועץ הגיש בקשה לעדכון פרטי בית ספר", prefKey: "notify_update_request_submitted" },
        { label: "יועץ הוסיף בית ספר חדש",              prefKey: "notify_school_created" },
        { label: "תפקיד של משתמש בצוות שונה",           prefKey: "notify_role_changed" },
        { label: "תויגתי בהערת פגישה",                   prefKey: "notify_mention" },
        { label: "תויגתי בהערת סגירת שנה",                 prefKey: "notify_closure_mention" },
        { label: "שיחה עם מספר ששמור אצל כמה אנשי קשר וממתינה לשיוך", prefKey: "notify_call_contact_ambiguous" },
        { label: "שיחה ממספר לא מוכר שלי הממתינה לשיוך לבית ספר", prefKey: "notify_voicenter_unknown_call" },
        { label: "שיחה ממספר ארגוני שאינו משויך לאף משתמש", prefKey: "notify_voicenter_rep_unmapped" },
        { label: "בסבב פגישות שיצרתי חסר ליועצים זמן לפגישות", prefKey: "notify_round_capacity" },
      ]
    : [
        { label: "הבקשה שלי לעדכון פרטים אושרה או נדחתה", prefKey: "notify_update_request_reviewed" },
        { label: "שויכתי לבית ספר חדש או הוסרתי",          prefKey: "notify_advisor_assignment" },
        { label: "תויגתי בהערת פגישה",                      prefKey: "notify_mention" },
        { label: "תויגתי בהערת סגירת שנה",                 prefKey: "notify_closure_mention" },
        { label: "שיחה ממספר לא מוכר שלי הממתינה לשיוך לבית ספר", prefKey: "notify_voicenter_unknown_call" },
      ];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-modal-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg flex flex-col max-h-[90vh] overflow-y-auto"
      >
        {/* Header */}
        <div className="flex items-center justify-between px-6 pt-6 pb-4 border-b border-slate-100">
          <h2 id="settings-modal-title" className="text-lg font-bold text-slate-900">התאמה אישית</h2>
          <button
            aria-label="סגור"
            onClick={onClose}
            className="text-slate-400 hover:text-slate-700 transition-colors p-1 rounded-lg hover:bg-slate-100"
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
            </svg>
          </button>
        </div>

        <div className="px-6 py-5 flex flex-col gap-6">
          {prefsError && (
            <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{prefsError}</p>
          )}
          {/* Meeting reminders section */}
          <div className="flex flex-col gap-3">
            <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">🗓️ פגישות</h3>
            <PrefToggle
              label="קבל תזכורות לפגישות"
              prefKey="meeting_reminder"
              prefs={prefs}
              saving={saving}
              savePrefs={savePrefs}
            />
            {(prefs?.meeting_reminder ?? true) && (
              <div className="flex items-center gap-3 pr-1">
                <label htmlFor="reminder-minutes-modal" className="text-xs text-slate-500 whitespace-nowrap">כמה זמן מראש?</label>
                <select
                  id="reminder-minutes-modal"
                  className="input-field text-sm py-1.5 flex-1"
                  value={prefs?.meeting_reminder_minutes ?? 10}
                  onChange={e => savePrefs({ meeting_reminder_minutes: Number(e.target.value) })}
                  disabled={saving || !prefs}
                >
                  <option value={5}>5 דקות לפני</option>
                  <option value={10}>10 דקות לפני</option>
                  <option value={15}>15 דקות לפני</option>
                  <option value={30}>30 דקות לפני</option>
                </select>
              </div>
            )}
          </div>

          {/* The daily "שעון נוכחות" reminder (attendance_reminders.py) — this user only. */}
          <div className="flex flex-col gap-1">
            <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">🕒 שעון נוכחות</h3>
            <PrefToggle
              label="תזכורת יומית על ימים שלא מילאתי בשעון הנוכחות"
              prefKey="notify_attendance_reminder"
              prefs={prefs}
              saving={saving}
              savePrefs={savePrefs}
            />
            <p className="text-xs text-slate-500 leading-snug">קופצת בבוקר רק אם הארגון הפעיל אותה ורק כשחסרים ימים.</p>
          </div>

          {/* The "ספר לנו מה קרה" window after an error (ErrorReportPopup.jsx) — this user only. */}
          <div className="flex flex-col gap-1">
            <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">🛟 תקלות</h3>
            <PrefToggle
              label="חלון 'ספר לנו מה קרה' כשיש תקלה"
              prefKey="show_error_popup"
              prefs={prefs}
              saving={saving}
              savePrefs={savePrefs}
            />
            <p className="text-xs text-slate-500 leading-snug">גם כשהחלון כבוי, פרטי התקלה מגיעים לצוות התמיכה אוטומטית.</p>
          </div>

          {/* Calendar sync email override */}
          {syncEmail !== null && (
            <div className="flex flex-col gap-2">
              <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">📅 סנכרון יומן Outlook</h3>
              <p className="text-xs text-slate-500 leading-snug">
                פגישות שנקבעות עבורך יסונכרנו ליומן ה-Outlook של הכתובת הזו. ברירת המחדל היא כתובת המייל שלך במערכת ({accountEmail || "—"}); שנו רק אם היומן הארגוני שלכם רשום תחת כתובת אחרת.
              </p>
              <div className="flex items-center gap-2">
                <label htmlFor="calendar-sync-email" className="sr-only">כתובת מייל לסנכרון יומן</label>
                <input
                  id="calendar-sync-email"
                  type="email"
                  className="input-field text-sm py-1.5 flex-1"
                  placeholder={accountEmail || "כתובת מייל"}
                  value={syncEmail}
                  onChange={e => setSyncEmail(e.target.value)}
                />
                <button
                  onClick={saveSyncEmail}
                  disabled={savingSyncEmail}
                  className="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-medium transition-colors disabled:opacity-50"
                >
                  {savingSyncEmail ? "שומר..." : "שמור"}
                </button>
              </div>
            </div>
          )}

          {/* Per-event toggles */}
          <div className="flex flex-col gap-1">
            <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-2">🔔 שלח לי התראה כאשר:</h3>
            {notifRows.map(({ label, prefKey }) => (
              <PrefToggle
                key={prefKey}
                label={label}
                prefKey={prefKey}
                prefs={prefs}
                saving={saving}
                savePrefs={savePrefs}
              />
            ))}
          </div>

          {role === "owner" && <CancelReviewAlertsSettings />}
        </div>

        {/* Footer */}
        <div className="px-6 pb-6 pt-2">
          <button
            onClick={onClose}
            className="w-full py-2.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-medium text-sm transition-colors"
          >
            סגור
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Meeting-files-arrived expandable detail
// ---------------------------------------------------------------------------

function MeetingFilesArrivedDetail({ meetingId, schoolId, academicYear }) {
  const [loading, setLoading] = useState(true);
  const [comparison, setComparison] = useState(null);
  const [files, setFiles] = useState([]);
  const [error, setError] = useState("");
  const [actionState, setActionState] = useState("idle"); // idle | working | sent | failed | started
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    Promise.all([
      axios.get(`/schools/meetings/${meetingId}/upload-comparison`, { params: { academic_year: academicYear } }),
      axios.get(`/schools/meetings/${meetingId}/uploaded-files`, { params: { academic_year: academicYear } }),
    ])
      .then(([cmpRes, filesRes]) => { setComparison(cmpRes.data); setFiles(filesRes.data || []); })
      .catch(() => setError("שגיאה בטעינת פרטי הקבצים"))
      .finally(() => setLoading(false));
  }, [meetingId, academicYear]);

  async function handleDownload(fileId, filename) {
    try {
      const res = await axios.get(`/schools/meetings/${meetingId}/uploaded-files/${fileId}/download`, {
        responseType: "blob",
      });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      // silently ignore
    }
  }

  async function handleRequestMissing() {
    setActionState("working");
    setActionError("");
    try {
      await axios.post(`/schools/meetings/${meetingId}/request-missing-files`);
      setActionState("sent");
    } catch {
      setActionState("failed");
    }
  }

  // "Click and continue": the check runs in the background — no waiting/navigating here.
  // Completion (success or failure) is reported later via the global bottom-left popup
  // (ReconciliationCompletedPopup), which keeps working no matter where the advisor is by then.
  async function handleRunCheck() {
    setActionState("working");
    try {
      await axios.post(`/analyze/meetings/${meetingId}/run-check-from-uploads`, null, { params: { academic_year: academicYear } });
      setActionState("started");
    } catch (err) {
      const detail = err.response?.data?.detail;
      setActionError(typeof detail === "string" ? detail : "");
      setActionState("failed");
    }
  }

  if (loading) return <p className="text-sm text-slate-500 py-3" role="status">טוען...</p>;
  if (error) return <p className="text-sm text-red-600 py-3" role="alert">{error}</p>;
  if (!comparison) return null;

  return (
    <div className="pt-2">
      {comparison.no_baseline_this_year && (
        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 mb-3">
          טרם בוצעה בדיקה עבור בית הספר בשנת הלימודים הנוכחית — לא ניתן לקבוע בוודאות שכל מה שנדרש התקבל.
        </p>
      )}

      {files.length > 0 && (
        <table className="w-full text-sm mb-3">
          <thead>
            <tr className="text-xs text-slate-400 border-b border-slate-100">
              <th scope="col" className="text-right font-medium pb-1.5">שם הקובץ</th>
              <th scope="col" className="text-right font-medium pb-1.5">סוג הקובץ</th>
            </tr>
          </thead>
          <tbody>
            {files.map(f => (
              <tr key={f.id} className="border-b border-slate-50 last:border-0">
                <td className="py-1.5">
                  <button type="button" onClick={() => handleDownload(f.id, f.filename)}
                    className="text-blue-600 hover:underline text-right">
                    {f.filename}
                  </button>
                </td>
                <td className="py-1.5 text-slate-600">{f.type_label}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <ul className="space-y-1 mb-3">
        {comparison.items.map((item, i) => (
          <li key={i} className="flex items-center gap-2 text-sm">
            <span aria-hidden="true" className={item.received ? "text-green-600" : "text-red-500"}>
              {item.received ? "✓" : "✗"}
            </span>
            <span className={item.received ? "text-slate-500" : "text-slate-700"}>
              {item.label}
              {item.no_expenses && <span className="text-xs text-slate-500"> (בית הספר סימן שאין הוצאות)</span>}
            </span>
          </li>
        ))}
      </ul>

      {actionState === "sent" && (
        <p className="text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-2 mb-2" role="status">
          נשלחה בקשה למנהלנית עם פירוט הקבצים החסרים.
        </p>
      )}
      {actionState === "started" && (
        <p className="text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-2 mb-2" role="status">
          הבדיקה הופעלה ברקע — תקבל/י הודעה כשהיא תסתיים, אפשר להמשיך לעבוד.
        </p>
      )}
      {actionState === "failed" && (
        <p className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2 mb-2" role="alert">
          {actionError || "אירעה שגיאה. נסה שוב."}
        </p>
      )}

      <div className="flex gap-2">
        <button type="button" onClick={handleRunCheck} disabled={actionState === "working" || actionState === "started" || files.length === 0}
          className="flex-1 text-sm py-2.5 rounded-xl font-medium text-white bg-green-700 hover:bg-green-800 transition-colors disabled:opacity-50">
          {actionState === "working" ? "מפעיל..." : actionState === "started" ? "הבדיקה פועלת ברקע" : "בצע בדיקה עם הקבצים שהתקבלו"}
        </button>
        {!comparison.all_received && (
          <button type="button" onClick={handleRequestMissing} disabled={actionState === "working" || actionState === "sent"}
            className="flex-1 text-sm py-2.5 rounded-xl font-medium text-white bg-amber-500 hover:bg-amber-600 transition-colors disabled:opacity-50">
            {actionState === "working" ? "שולח..." : "שלח בקשה מחודשת למנהלנית"}
          </button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Single notification row
// ---------------------------------------------------------------------------

function NotificationRow({ notif, isExpanded, onToggle, onRead, onReload, onDeleteApproved, onContactChangeMeetings, onContactChangeWarning, role }) {
  const navigate = useNavigate();
  const { openTask } = useTasks();
  const { addCallAttribReminder, addMeetingCallQuestionReminder } = useMeetingReminders();
  const { openMeetingNotes } = useMeetingNotes();
  const icon      = TYPE_ICON[notif.type] || "🔔";
  const data      = notif.data || {};
  // ⏰ on a personal note: the note's text is in the title (one line); the row's end opens the
  // whole note when it doesn't fit, the rest of the row goes to the note.
  const isNoteReminder = notif.type === "personal_note_reminder";
  const title     = isNoteReminder ? noteReminderTitle(notif) : (data.title || "התראה");
  const titleRef = useRef(null);
  const [titleCut, setTitleCut] = useState(false);
  useLayoutEffect(() => {
    const el = titleRef.current;
    if (!isNoteReminder || !el) return;
    const measure = () => setTitleCut(el.scrollWidth > el.clientWidth + 1 || noteReminderText(notif).includes("\n"));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [isNoteReminder, notif]);
  const isProfileRequest = notif.type === "profile_update_request_submitted";
  const isActionable = notif.type === "update_request_submitted" || isProfileRequest;
  // A request already reviewed (by anyone) needs no attention — never show it as unread.
  const isRequestResolved = isActionable && !!data.request_status && data.request_status !== "pending";
  const isUnread  = !notif.read_at && !isRequestResolved;
  // Per-field "החלטה" column data — stored decisions, else derived from the overall status.
  const resolution = isRequestResolved ? {
    reviewer: data.request_reviewer_name || null,
    resolvedAt: data.request_resolved_at || null,
    decisions: Object.fromEntries(
      Object.keys(data.proposed_changes || {}).filter(k => k !== "_action").map(k => [
        k, data.request_field_decisions?.[k] || (data.request_status === "rejected" ? "rejected" : "approved"),
      ])
    ),
  } : null;
  const isResultExpandable = (
    notif.type === "update_request_approved" ||
    notif.type === "update_request_rejected" ||
    notif.type === "update_request_result"
  ) && !!data.proposed_changes;
  const isFilesArrived = notif.type === "meeting_files_arrived" && !!notif.ref_id;
  // "בקשת קבצים לבדיקה" — ref_id is the request's batch; only its sender gets this.
  const isCheckFilesArrived = notif.type === "check_files_arrived" && !!notif.ref_id && !!notif.school_id;
  const isCallResolvable = notif.type === "call_contact_ambiguous" && !!data.call_id;
  // "פגישות שהתאריך שלהן עבר" — expands to the live list; marked read by the server once it empties.
  // Live lists the server marks read when they empty (overdue meetings, "יועץ מלווה טרם הוגדר").
  const isOverdue = notif.type === "meeting_overdue_status" || notif.type === "meeting_overdue_summary"
    || notif.type === "advisor_pending_daily" || notif.type === "attendance_missing_daily";

  const [reviewNote, setReviewNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [callResolveError, setCallResolveError] = useState("");
  const [reviewError, setReviewError] = useState("");
  const [resolvedSchoolId, setResolvedSchoolId] = useState(null);
  const [fieldDecisions, setFieldDecisions] = useState({});  // { [fieldKey]: "pending" | "approved" | "rejected" }
  // Initialize from DB status so remounting after navigation shows the correct state
  const [reviewed, setReviewed] = useState(() => {
    if (!isActionable) return null;
    const s = data.request_status;
    if (s === "approved") return "approved";
    if (s === "rejected") return "rejected";
    return null;
  }); // null | "approved" | "rejected" | "already_done"
  // True only when THIS viewer performed the action — distinguishes "I approved" from "already processed by someone else"
  const [reviewedByViewer, setReviewedByViewer] = useState(false);

  function setFieldDecision(field, decision) {
    setFieldDecisions(prev => ({ ...prev, [field]: decision }));
  }

  async function handleNavigate() {
    // Actionable notifications (approve/reject) only get marked read after the review action,
    // not on simple expand — otherwise the buttons disappear before the user can act.
    if (isUnread && !isActionable && !isCallResolvable && !isOverdue) onRead(notif.id);
    if (notif.type === "task_send_problems" && data.task_id) {
      // Tasks aren't a routed page — they open as a floating TaskPanel via TasksContext, not
      // navigate(). TaskPanel itself auto-opens the 'בעיות' screen (meeting tasks only — see
      // TaskPanel.jsx) when the loaded task has has_meeting_send_problems, so opening it here
      // is enough to land on the right screen either way.
      openTask(data.task_id);
    } else if (notif.type === "person_task_assigned" || notif.type === "person_task_updated" || notif.type === "person_task_reminder") {
      // Person-tasks live in "אזור אישי" (no floating-window equivalent — TasksContext is
      // school-task-specific), so this navigates there instead of calling openTask(). For
      // person_task_updated, the "what changed" explanation is already embedded directly in
      // the notification's title (see patch_person_task) — no separate expand step needed.
      // ?tab=tasks (ProfilePage.jsx's own tab id) — without it, ProfilePage defaults to
      // "meetings" (the first tab), landing the user on the wrong sub-tab.
      navigate("/profile?tab=tasks");
    } else if (notif.type === "person_task_routing_problem") {
      // Sent to the task's creator (manager/owner) — the fix happens in the admin table, not
      // the personal area.
      navigate("/admin?tab=tasks");
    } else if (notif.type === "voicenter_unknown_call" && data.call_id) {
      // Re-open the same interrupting popup flow used by the Sidebar poll.
      try { sessionStorage.removeItem(`call-attrib-${data.call_id}`); } catch {}
      addCallAttribReminder({
        call_id: data.call_id,
        counterpart_phone: data.counterpart_phone,
        counterpart_phone_display: data.counterpart_phone,
        call_time: data.call_time,
      });
      if (isUnread) onRead(notif.id);
    } else if (notif.type === "meeting_call_question" && data.question_id) {
      // "השיחה שלך קשורה לפגישה של X?" — reopens the same popup with the question's live state.
      try {
        const res = await axios.get(`/schools/meetings/call-questions/${data.question_id}`);
        const q = res.data?.question;
        if (q?.status === "pending" && q.candidates?.length) {
          try { sessionStorage.removeItem(`meeting-call-q-${q.id}`); } catch {}
          addMeetingCallQuestionReminder(q);
        } else if (data.school_id) {
          navigate(`/school/${data.school_id}?tab=meetings`);
        }
      } catch {
        if (data.school_id) navigate(`/school/${data.school_id}?tab=meetings`);
      }
      if (isUnread) onRead(notif.id);
    } else if (isNoteReminder) {
      navigate(noteReminderLink(notif));
    } else if ((notif.type === "mention" || notif.type === "note_email_bounced") && data.meeting_id) {
      // Opens the floating meeting-notes window directly (it's mounted globally above the
      // router — see MeetingNotesContext) instead of just navigate()-ing to the school page,
      // so the tagged note opens and is highlighted from wherever the user currently is,
      // without losing whatever they were doing. data.deeplink stays as a fallback for older
      // mention notifications sent before this field existed.
      if (isUnread) onRead(notif.id);
      openMeetingNotes({
        meetingId: data.meeting_id,
        schoolId: notif.school_id,
        schoolName: data.school_name,
        schoolAuthority: data.school_authority,
        schoolSymbol: data.school_symbol,
        highlightNoteId: data.note_id,
      });
    } else if (isActionable || isResultExpandable || isFilesArrived || isCheckFilesArrived || isCallResolvable || isOverdue) {
      onToggle(notif.id);
    } else if (data.deeplink) {
      navigate(data.deeplink);
    } else {
      onToggle(notif.id);
    }
  }

  async function handleReview(status, approvedFields = null, contactDecisions = null) {
    if (submitting || reviewed) return;
    setReviewError("");
    const schoolId = notif.school_id || data.school_id;
    // Approving takes a contact's email off the card while they're still invited to a future
    // meeting → ask first; "ביטול שינויים" leaves the request pending.
    if (status === "approved" && !isProfileRequest && !data.is_delete_request && !contactDecisions && schoolId) {
      setSubmitting(true);
      const all = data.proposed_changes || {};
      const changes = approvedFields === null ? all : Object.fromEntries(Object.entries(all).filter(([k]) => approvedFields.includes(k)));
      const affected = await previewContactChange(schoolId, changes);
      setSubmitting(false);
      if (affected.length) {
        onContactChangeMeetings?.(affected, decisions => handleReview(status, approvedFields, decisions));
        return;
      }
    }
    setSubmitting(true);
    try {
      const body = { status, reviewer_note: reviewNote || null };
      if (approvedFields !== null) body.approved_fields = approvedFields;
      const endpoint = isProfileRequest
        ? `/schools/profile-update-requests/${notif.ref_id}`
        : `/schools/update-requests/${notif.ref_id}`;
      const res = await axios.patch(endpoint, body);
      setReviewed(status);
      setReviewedByViewer(true);
      onRead(notif.id);
      if (status === "approved" && data.is_delete_request && data.school_name) {
        onDeleteApproved?.(data.school_name, res.data?.school_status);
      }
      if (status === "approved" && contactDecisions?.length) {
        const decisionsError = await applyContactChangeDecisions(schoolId, contactDecisions);
        if (decisionsError) onContactChangeWarning?.(decisionsError);
      }
      setTimeout(() => {
        onToggle(notif.id);
        onReload();
      }, 2500);
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (detail?.code === "symbol_taken") {
        // Nothing was applied — the request stays pending.
        setReviewError(`${detail.message}. שום דבר לא נשמר. אפשר לאשר את שאר השדות בלי סמל המוסד, או לדחות את הבקשה. אם שני הכרטיסים הם של אותו בית ספר — פנו לתמיכה ונאחד אותם.`);
      } else if (err.response?.status === 400) {
        // Request was already processed (e.g. race condition or double-click)
        setReviewed("already_done");
        setTimeout(() => { onToggle(notif.id); onReload(); }, 2500);
      } else {
        console.error("handleReview failed:", err?.response?.status, err?.response?.data, err?.message);
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResolveCallSchool(option) {
    if (submitting || resolvedSchoolId) return;
    setSubmitting(true);
    setCallResolveError("");
    try {
      await axios.patch(`/calls/calls/${data.call_id}/resolve-contact-school`, option.body);
      setResolvedSchoolId(option.schoolId);
      onRead(notif.id);
      setTimeout(() => { onToggle(notif.id); onReload(); }, 2000);
    } catch (err) {
      setCallResolveError(err.response?.data?.detail || "אירעה שגיאה בשיוך השיחה — נסה שוב");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className={`rounded-2xl transition-colors ${
        isUnread ? "bg-blue-50/60 border border-blue-100" : "bg-white border border-slate-100"
      }`}
    >
      {/* Row header */}
      <div className="flex items-stretch">
      <button
        className="flex-1 min-w-0 flex items-center gap-3 px-4 py-3.5 text-right"
        onClick={handleNavigate}
        aria-expanded={isNoteReminder ? undefined : isExpanded}
      >
        {/* Unread dot */}
        <span className={`w-2 h-2 rounded-full flex-shrink-0 mt-0.5 ${isUnread ? "bg-blue-500" : "bg-transparent"}`} aria-hidden="true" />

        <span className="text-xl flex-shrink-0" aria-hidden="true">{icon}</span>

        <span className={`flex-1 min-w-0 text-sm leading-snug text-right ${isUnread ? "font-semibold text-slate-900" : "font-normal text-slate-600"}`}>
          {isNoteReminder ? <span ref={titleRef} className="block truncate">{title}</span> : title}
          <NotePreview notif={notif} className="block mt-1 text-xs font-normal text-slate-500 line-clamp-2" />
        </span>

        <span className="text-xs text-slate-400 flex-shrink-0 whitespace-nowrap">{timeAgo(notif.created_at)}</span>

        {(isActionable || isResultExpandable || isFilesArrived || isCheckFilesArrived || isCallResolvable || isOverdue) && (
          <span aria-hidden="true" className={`text-slate-400 transition-transform ${isExpanded ? "rotate-90" : ""}`}>›</span>
        )}
      </button>
      {isNoteReminder && titleCut && (
        <button type="button" onClick={() => onToggle(notif.id)} aria-expanded={isExpanded}
          aria-label={isExpanded ? "הסתר את נוסח הפתק" : "הצג את כל נוסח הפתק"} title={isExpanded ? "הסתר" : "הצג את כל הפתק"}
          className="flex-shrink-0 px-3 text-slate-400 hover:text-slate-700 hover:bg-slate-50 rounded-l-2xl">
          <span aria-hidden="true" className={`inline-block transition-transform ${isExpanded ? "rotate-90" : ""}`}>›</span>
        </button>
      )}
      </div>

      {/* Expanded: the whole note of a reminder */}
      {isExpanded && isNoteReminder && (
        <div className="px-4 pb-4 border-t border-slate-100">
          <p className="text-sm text-slate-700 leading-relaxed pt-3" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
            {noteReminderText(notif)}
          </p>
          <button type="button" onClick={handleNavigate} className="mt-2 text-sm text-blue-700 underline">לפתק באזור האישי</button>
        </div>
      )}

      {/* Expanded: ambiguous-contact call — pick which school (or which contact) it belongs to */}
      {isExpanded && isCallResolvable && (
        <div className="px-4 pb-4 border-t border-slate-100">
          <p className="text-sm text-slate-600 leading-relaxed pt-3">{data.text}</p>
          {resolvedSchoolId ? (
            <div role="status" className="mt-3 py-3 px-4 rounded-xl text-sm font-semibold text-center bg-green-50 text-green-700 border border-green-200">
              ✓ השיחה שויכה בהצלחה
            </div>
          ) : (
            <div className="mt-3 flex flex-col gap-2">
              {ambiguousCallOptions(data).options.map(o => (
                <button
                  key={o.key}
                  type="button"
                  disabled={submitting}
                  onClick={() => handleResolveCallSchool(o)}
                  className="text-sm py-2.5 px-4 rounded-xl font-medium text-slate-700 bg-slate-100 hover:bg-blue-100 hover:text-blue-800 transition-colors disabled:opacity-50"
                >
                  {o.label}
                  {o.sub && <span className="block text-xs font-normal text-slate-500">{o.sub}</span>}
                </button>
              ))}
            </div>
          )}
          {callResolveError && (
            <p role="alert" className="text-sm text-red-600 mt-2">{callResolveError}</p>
          )}
        </div>
      )}

      {/* Expanded: a round's advisors short of time (round_capacity_daily) — what, and the round */}
      {/* Expanded: a round moved a school's meeting to / from this advisor ("להחיל" of "מה אם") */}
      {isExpanded && notif.type === "round_meeting_reassigned" && (
        <div className="px-4 pb-4 pt-3 border-t border-slate-100">
          <p className="text-sm text-slate-700 leading-relaxed">{data.text}. כרטיס בית הספר לא השתנה — זה רק לסבב הזה.</p>
        </div>
      )}

      {isExpanded && notif.type === "round_capacity_alert" && (
        <div className="px-4 pb-4 pt-3 border-t border-slate-100 flex flex-col gap-2">
          <p className="text-sm text-slate-700 leading-relaxed">{data.text}</p>
          {data.deeplink && <a href={data.deeplink} className="text-sm text-blue-700 underline self-start">ללוח הסבב — "שעות ליועצים"</a>}
        </div>
      )}

      {/* Expanded: schools that left a round because their details changed — put back or confirm */}
      {isExpanded && notif.type === "round_school_removed" && (
        <div className="px-4 pb-4 pt-3 border-t border-slate-100">
          <NotificationMembershipPanel notificationId={notif.id} />
        </div>
      )}

      {/* Expanded: meetings past their date still "נקבעה" — update their status in place */}
      {isExpanded && isOverdue && (
        <div className="px-4 pb-4 pt-3 border-t border-slate-100">
          {notif.type === "advisor_pending_daily"
            ? <AdvisorPendingPanel />
            : notif.type === "attendance_missing_daily"
            ? <AttendanceMissingPanel month={notif.data?.month} />
            : <OverdueMeetingsPanel mode={notif.type === "meeting_overdue_summary" ? "summary" : "personal"} />}
        </div>
      )}

      {/* Expanded: uploaded-files comparison + actions (meeting_files_arrived) */}
      {isExpanded && isFilesArrived && (
        <div className="px-4 pb-4 border-t border-slate-100">
          <MeetingFilesArrivedDetail meetingId={notif.ref_id} schoolId={notif.school_id} academicYear={notif.data?.academic_year} />
        </div>
      )}

      {/* Expanded: the check file request — files, what's missing, "הרץ בדיקה" (check_files_arrived) */}
      {isExpanded && isCheckFilesArrived && (
        <div className="px-4 pb-4 pt-3 border-t border-slate-100">
          <CheckFileRequestsList schoolId={notif.school_id} batchId={notif.ref_id} />
          <button type="button" onClick={() => navigate(`/school/${notif.school_id}?tab=checks${notif.data?.academic_year ? `&year=${encodeURIComponent(notif.data.academic_year)}` : ""}`)}
            className="mt-2 text-sm text-blue-800 underline">
            לטאב הבדיקות של בית הספר
          </button>
        </div>
      )}

      {/* Expanded: result diff for advisor (approved/rejected notification) */}
      {isExpanded && isResultExpandable && (
        <div className="px-4 pb-4 border-t border-slate-100">
          <RequestResultDiff
            changes={data.proposed_changes}
            approvedFields={data.approved_fields ?? null}
            status={
              notif.type === "update_request_approved" ? "approved" :
              notif.type === "update_request_result" ? (data.status || "approved") :
              "rejected"
            }
          />
          {data.reviewer_note && (
            <p className="text-xs text-slate-500 mt-3 italic">הערת סוקר: {data.reviewer_note}</p>
          )}
        </div>
      )}

      {/* Expanded: inline diff + approve/reject */}
      {isExpanded && isActionable && (() => {
        const isDeleteRequest = data.is_delete_request === true;
        return (
          <div className="px-4 pb-4 border-t border-blue-100">
            {!isDeleteRequest && (() => {
              const entries = Object.entries(data.proposed_changes || {}).filter(([k]) => k !== "_action");
              const isMultiField = entries.length > 1;
              return (
                <ProposedChangesDiff
                  changes={data.proposed_changes}
                  currentValues={data.current_values}
                  fieldDecisions={isMultiField ? fieldDecisions : undefined}
                  onDecide={isMultiField && !reviewed ? setFieldDecision : undefined}
                  resolution={resolution}
                />
              );
            })()}

            {resolution ? (
              isDeleteRequest && (
                <p className="mt-4 text-sm text-slate-700">
                  בקשת המחיקה {data.request_status === "approved" ? "אושרה" : "נדחתה"}
                  {resolution.reviewer && <> ע"י {resolution.reviewer}</>}
                  {resolution.resolvedAt && <span className="text-slate-400"> · {formatUpdateDate(resolution.resolvedAt)}</span>}
                </p>
              )
            ) : reviewed ? (
              <div
                role="status"
                aria-label={
                  reviewedByViewer && reviewed === "approved" ? "הבקשה אושרה" :
                  reviewedByViewer && reviewed === "rejected" ? "הבקשה נדחתה" :
                  "הבקשה כבר טופלה"
                }
                className={`mt-4 py-3 px-4 rounded-xl text-sm font-semibold text-center ${
                  reviewedByViewer && reviewed === "approved"
                    ? "bg-green-50 text-green-700 border border-green-200"
                    : reviewedByViewer && reviewed === "rejected"
                    ? "bg-red-50 text-red-700 border border-red-200"
                    : "bg-slate-50 text-slate-600 border border-slate-200"
                }`}
              >
                {reviewedByViewer && reviewed === "approved"
                  ? (isDeleteRequest ? "✓ בית הספר נמחק בהצלחה" : "✓ השינויים אושרו ויושמו בהצלחה")
                  : reviewedByViewer && reviewed === "rejected"
                  ? "✗ הבקשה נדחתה"
                  : "ℹ בקשה זו כבר טופלה"}
              </div>
            ) : (role === "owner" || role === "manager") && (
              <div className="mt-4 flex flex-col gap-2">
                {!isDeleteRequest && (
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor={`note-${notif.id}`} className="text-xs text-slate-500">הערה (אופציונלי)</label>
                    <input
                      id={`note-${notif.id}`}
                      className="input-field text-sm"
                      placeholder="הערה לסוקר..."
                      value={reviewNote}
                      onChange={e => setReviewNote(e.target.value)}
                      disabled={submitting}
                    />
                  </div>
                )}
                {reviewError && <p role="alert" className="text-sm text-red-600">{reviewError}</p>}
                <div className="flex gap-2 justify-center">
                  <button
                    className="btn-green-light text-sm flex-1 py-2 disabled:opacity-50"
                    onClick={() => {
                      if (isDeleteRequest) { handleReview("approved"); return; }
                      const entries = Object.entries(data.proposed_changes || {}).filter(([k]) => k !== "_action");
                      const isMultiField = entries.length > 1;
                      if (!isMultiField) { handleReview("approved"); return; }
                      const hasDecisions = Object.values(fieldDecisions).some(d => d !== "pending");
                      const approvedList = entries.filter(([k]) => fieldDecisions[k] !== "rejected").map(([k]) => k);
                      if (approvedList.length === 0) { handleReview("rejected"); return; }
                      handleReview("approved", hasDecisions ? approvedList : null);
                    }}
                    disabled={submitting}
                  >
                    {submitting ? "שולח..." : isDeleteRequest ? "✓ אשר מחיקה" : (() => {
                      const entries = Object.entries(data.proposed_changes || {}).filter(([k]) => k !== "_action");
                      const hasRejected = entries.some(([k]) => fieldDecisions[k] === "rejected");
                      return hasRejected ? "✓ אשר שדות נבחרים" : "✓ אשר שינויים";
                    })()}
                  </button>
                  <button
                    className="text-sm flex-1 py-2 rounded-xl font-medium text-white bg-red-500 hover:bg-red-600 transition-colors disabled:opacity-50"
                    onClick={() => handleReview("rejected")}
                    disabled={submitting}
                  >
                    ✕ דחה הכל
                  </button>
                </div>
              </div>
            )}

            {data.reviewer_note && !reviewed && (
              <p className="text-xs text-slate-500 mt-3 italic">הערת סוקר: {data.reviewer_note}</p>
            )}
            {resolution && data.request_reviewer_note && (
              <p className="text-xs text-slate-600 mt-3 bg-slate-50 rounded px-2 py-1">הערת המאשר/ת: {data.request_reviewer_note}</p>
            )}
          </div>
        );
      })()}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Recycle bin info modal
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------

export default function NotificationsPage() {
  const [items, setItems]           = useState([]);
  const [loading, setLoading]       = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [hasMore, setHasMore]       = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [role, setRole]             = useState("advisor");
  const [expandedId, setExpandedId] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [removedInfo, setRemovedInfo] = useState(null);
  // Asked before approving a contact change: {items, resume(decisions)}.
  const [contactChangeMeetings, setContactChangeMeetings] = useState(null);
  const [contactChangeWarning, setContactChangeWarning] = useState("");
  // "טרם נקראו" filter — remembered per browser.
  const [unreadOnly, setUnreadOnly] = useState(() => {
    try { return localStorage.getItem(UNREAD_ONLY_KEY) === "1"; } catch { return false; }
  });
  const unreadOnlyRef = useRef(unreadOnly);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  // Ignores a page answer that arrives after the filter was switched.
  const loadSeqRef = useRef(0);
  const headerRef = useRef(null);
  const listScrollRef = useRef(null);
  // Tracks how many rows have been consumed from the DB-side range window (offset+limit
  // per page). This must NOT be derived from items.length: the backend excludes
  // goal_auto_updated rows from the returned page after slicing the window, so the
  // number of items actually appended to the list can be less than NOTIF_PAGE_SIZE even
  // though that many rows were consumed — using items.length as the next offset would
  // re-request an already-consumed row range and produce duplicate ids/keys.
  const offsetRef = useRef(0);

  async function load() {
    offsetRef.current = 0;
    const seq = ++loadSeqRef.current;
    try {
      const res = await axios.get("/schools/notifications", {
        params: { limit: NOTIF_PAGE_SIZE, offset: 0, unread_only: unreadOnlyRef.current },
      });
      if (seq !== loadSeqRef.current) return;
      offsetRef.current = NOTIF_PAGE_SIZE;
      setItems(res.data.items || []);
      setHasMore(!!res.data.has_more);
      setUnreadCount(res.data.count || 0);
    } catch {
      // silent
    } finally {
      setLoading(false);
    }
  }

  const loadingMoreRef = useRef(false);

  const loadMore = useCallback(async () => {
    if (loadingMoreRef.current) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    const seq = loadSeqRef.current;
    try {
      const res = await axios.get("/schools/notifications", {
        params: { limit: NOTIF_PAGE_SIZE, offset: offsetRef.current, unread_only: unreadOnlyRef.current },
      });
      if (seq !== loadSeqRef.current) return;
      offsetRef.current += NOTIF_PAGE_SIZE;
      setItems(prev => {
        // Defensive de-dupe: a notification created between page loads can shift the
        // offset-based DB window and cause an id to appear on two consecutive pages.
        const seen = new Set(prev.map(n => n.id));
        const fresh = (res.data.items || []).filter(n => !seen.has(n.id));
        return [...prev, ...fresh];
      });
      setHasMore(!!res.data.has_more);
    } catch {
      // silent
    } finally {
      loadingMoreRef.current = false;
      setLoadingMore(false);
    }
  }, []);

  const handleListScroll = useCallback(() => {
    const el = listScrollRef.current;
    if (!el || !hasMore || loadingMore) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight < NOTIF_SCROLL_THRESHOLD) {
      loadMore();
    }
  }, [hasMore, loadingMore, loadMore]);

  useEffect(() => {
    (async () => {
      const { data: { session } } = await supabase.auth.getSession();
      if (session) setRole(session.user.user_metadata?.role || "advisor");
      try {
        const me = await axios.get("/schools/users/me");
        setRole(me.data.role || "advisor");
      } catch {}
      load();
    })();
  }, []);

  const handleToggle = useCallback((id) => {
    setExpandedId(prev => prev === id ? null : id);
  }, []);

  const handleRead = useCallback((id) => {
    axios.patch(`/schools/notifications/${id}/read`).catch(() => {});
    // Under "טרם נקראו" the row stays on screen, but it left the server's unread window —
    // step the next page back by one so no notification is skipped.
    const current = itemsRef.current.find(n => n.id === id);
    if (unreadOnlyRef.current && current && !current.read_at) {
      offsetRef.current = Math.max(0, offsetRef.current - 1);
    }
    setItems(prev => {
      const target = prev.find(n => n.id === id);
      if (target && !target.read_at) {
        setUnreadCount(c => Math.max(0, c - 1));
      }
      return prev.map(n => n.id === id ? { ...n, read_at: new Date().toISOString() } : n);
    });
  }, []);

  async function handleMarkAll() {
    setMarkingAll(true);
    try {
      await axios.patch("/schools/notifications/read-all");
      const now = new Date().toISOString();
      if (unreadOnlyRef.current) {
        loadSeqRef.current++;
        setItems([]);
        setHasMore(false);
      } else {
        setItems(prev => prev.map(n => ({ ...n, read_at: n.read_at || now })));
      }
      setUnreadCount(0);
    } finally {
      setMarkingAll(false);
    }
  }

  function changeFilter(next) {
    if (next === unreadOnlyRef.current) return;
    unreadOnlyRef.current = next;
    setUnreadOnly(next);
    try { localStorage.setItem(UNREAD_ONLY_KEY, next ? "1" : "0"); } catch {}
    setExpandedId(null);
    setItems([]);
    setHasMore(false);
    setLoading(true);
    if (listScrollRef.current) listScrollRef.current.scrollTop = 0;
    load();
  }

  const rowVirtualizer = useRowVirtualizer(items, {
    estimateSize: 90,
    getItemKey: n => n.id,
    scrollRef: listScrollRef,
  });

  return (
    <div dir="rtl" className="bg-scene min-h-screen">
      <Sidebar dark />
      <div style={{ marginRight: "var(--sidebar-w, 240px)", transition: "margin-right 0.25s cubic-bezier(0.4,0,0.2,1)" }}>
        <div className="max-w-[84rem] mx-auto px-6 py-10">

          {/* Header */}
          <div ref={headerRef} className="relative flex items-center justify-between mb-8 gap-3">
            <div>
              <h1 className="text-2xl font-bold text-slate-900">התראות</h1>
              {!loading && unreadCount > 0 && (
                unreadOnly ? (
                  <p className="text-sm text-slate-500 mt-0.5">{unreadCount} התראות שטרם נקראו</p>
                ) : (
                  <button
                    type="button"
                    onClick={() => changeFilter(true)}
                    className="text-sm text-slate-500 mt-0.5 hover:text-blue-700 hover:underline"
                    title="הצג רק את ההתראות שטרם נקראו"
                  >
                    {unreadCount} התראות שטרם נקראו
                  </button>
                )
              )}
            </div>
            <div className="flex items-center gap-2">
              <div role="group" aria-label="אילו התראות להציג" className="flex items-center p-0.5 rounded-xl bg-slate-100 border border-slate-200">
                <button
                  type="button"
                  aria-pressed={!unreadOnly}
                  onClick={() => changeFilter(false)}
                  className={`text-sm font-medium px-3 py-1.5 rounded-lg transition-colors ${!unreadOnly ? "bg-white text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                >
                  הכל
                </button>
                <button
                  type="button"
                  aria-pressed={unreadOnly}
                  onClick={() => changeFilter(true)}
                  className={`text-sm font-medium px-3 py-1.5 rounded-lg transition-colors ${unreadOnly ? "bg-white text-blue-700 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                >
                  טרם נקראו{unreadCount > 0 ? ` (${unreadCount})` : ""}
                </button>
              </div>
              {unreadCount > 0 && (
                <button
                  className="text-sm font-medium text-blue-600 hover:text-blue-800 px-3 py-2 rounded-xl hover:bg-blue-50 transition-colors disabled:opacity-50"
                  onClick={handleMarkAll}
                  disabled={markingAll}
                >
                  {markingAll ? "מעדכן..." : "כבר קראתי הכל"}
                </button>
              )}
              <button
                aria-label="הגדרות התראות"
                aria-expanded={showSettings}
                className="flex items-center gap-1.5 text-sm font-medium text-slate-600 hover:text-slate-900 px-3 py-2 rounded-xl hover:bg-slate-100 transition-colors"
                onClick={() => setShowSettings(v => !v)}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
                התאמה אישית
              </button>
            </div>

            {showSettings && (
              <SettingsModal onClose={() => setShowSettings(false)} role={role} />
            )}
          </div>

          {/* Active filter bar — same look as the home screen's "סינונים פעילים" */}
          {unreadOnly && (
            <div role="status" className="mb-3 flex flex-wrap items-center gap-2 px-3 py-2 rounded-xl bg-blue-50 border border-blue-200 text-sm">
              <span className="font-medium text-blue-800">סינון פעיל:</span>
              <span className="inline-flex items-center gap-1 pl-1 pr-2.5 py-0.5 rounded-full bg-white border border-blue-200 text-blue-800">
                מוצגות רק התראות שטרם נקראו
                <button
                  type="button"
                  onClick={() => changeFilter(false)}
                  className="w-5 h-5 rounded-full hover:bg-blue-100 leading-none"
                  aria-label="הסר סינון: טרם נקראו"
                >
                  ✕
                </button>
              </span>
              <button type="button" onClick={() => changeFilter(false)} className="mr-auto text-blue-700 underline hover:text-blue-900">
                הצג את כל ההתראות
              </button>
            </div>
          )}

          {/* Loading */}
          {loading && (
            <div role="status" aria-label="טוען התראות" className="flex justify-center py-20">
              <div aria-hidden="true" className="spinner w-10 h-10" />
            </div>
          )}

          {/* Empty state */}
          {!loading && items.length === 0 && (
            unreadOnly ? (
              <div className="glass-card rounded-2xl p-12 text-center text-slate-500">
                <p className="text-4xl mb-3" aria-hidden="true">🎉</p>
                <p className="font-medium">אין התראות שטרם נקראו</p>
                <button type="button" onClick={() => changeFilter(false)} className="btn-ghost text-sm px-4 py-2 mt-3">
                  הצג את כל ההתראות
                </button>
              </div>
            ) : (
              <div className="glass-card rounded-2xl p-12 text-center text-slate-500">
                <p className="text-4xl mb-3">🔔</p>
                <p className="font-medium">אין התראות</p>
                <p className="text-sm mt-1">כאן יופיעו כל ההתראות הרלוונטיות לחשבונך</p>
              </div>
            )
          )}

          {/* Notifications list — virtualized, loads more pages as the user scrolls near the bottom */}
          {!loading && items.length > 0 && (
            <div
              ref={listScrollRef}
              onScroll={handleListScroll}
              className="overflow-auto max-h-[70vh] min-h-[160px]"
              role="list"
              aria-label="רשימת התראות"
            >
              {rowVirtualizer.padTop > 0 && <div style={{ height: rowVirtualizer.padTop }} aria-hidden="true" />}
              {rowVirtualizer.items.map(vi => {
                const notif = items[vi.index];
                if (!notif) return null;
                return (
                  <div
                    key={notif.id}
                    data-index={vi.index}
                    ref={rowVirtualizer.virtualizer.measureElement}
                    role="listitem"
                    className="pb-2"
                  >
                    <NotificationRow
                      notif={notif}
                      isExpanded={expandedId === notif.id}
                      onToggle={handleToggle}
                      onRead={handleRead}
                      onReload={load}
                      onContactChangeMeetings={(items, resume) => setContactChangeMeetings({ items, resume })}
                      onContactChangeWarning={setContactChangeWarning}
                      onDeleteApproved={(schoolName, status) => setRemovedInfo({ schoolName, ...(status === "directory" ? { directoryCount: 1 } : { recycleCount: 1 }) })}
                      role={role}
                    />
                  </div>
                );
              })}
              {rowVirtualizer.padBottom > 0 && <div style={{ height: rowVirtualizer.padBottom }} aria-hidden="true" />}
              {loadingMore && (
                <div role="status" aria-label="טוען עוד התראות" className="flex justify-center py-4">
                  <div aria-hidden="true" className="spinner w-6 h-6" />
                </div>
              )}
            </div>
          )}
        </div>
      </div>
      {removedInfo && <SchoolRemovedModal {...removedInfo} onClose={() => setRemovedInfo(null)} />}
      {contactChangeMeetings && (
        <ContactChangeMeetingsModal
          items={contactChangeMeetings.items}
          confirmLabel="אשר את הבקשה"
          onCancel={() => setContactChangeMeetings(null)}
          onConfirm={decisions => {
            const { resume } = contactChangeMeetings;
            setContactChangeMeetings(null);
            resume(decisions);
          }}
        />
      )}
      {contactChangeWarning && (
        <div role="alert" dir="rtl"
          className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 bg-white border border-red-200 shadow-lg rounded-xl px-4 py-3 flex items-center gap-3 text-sm text-red-700">
          <span>{contactChangeWarning}</span>
          <button type="button" onClick={() => setContactChangeWarning("")} aria-label="סגור הודעה"
            className="text-slate-400 hover:text-slate-600">✕</button>
        </div>
      )}
    </div>
  );
}
