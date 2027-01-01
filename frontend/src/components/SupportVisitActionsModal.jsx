import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";

// Hebrew names of the tables a support-mode action changes (support_access_log.tables).
// A table without a name here is shown by its technical name.
const TABLE_LABEL = {
  schools: "פרטי בית ספר",
  school_year_admin_data: "פרטי ליווי",
  school_notes: "הערות בכרטיס",
  school_files: "קבצים בכרטיס",
  partial_row_updates: "עדכונים חלקיים",
  school_goals: "יעדים",
  gefen_accounts: "חשבונות גפן",
  gefen_year_closures: "סגירת שנה",
  year_closure_notes: "הערות סגירת שנה",
  control_letters: "מכתבי בקרה",
  advisor_schools: "יועצים מלווים",
  school_advisors_gefen: "יועצים מלווים",
  school_advisors_current: "יועצים מלווים",
  school_advisors_district: "יועצים מלווים",
  school_update_requests: "בקשות עדכון",
  school_activity: "תיעוד פעולות",
  meetings: "פגישות",
  meeting_notes: "הערות פגישה",
  meeting_activity: "תיעוד פגישה",
  meeting_call_links: "שיוך שיחות לפגישות",
  meeting_request_resolutions: "בקשות קביעת פגישה",
  meeting_booking_tokens: "קישורים לקביעת פגישה",
  check_logs: "בדיקות",
  org_tasks: "משימות",
  org_task_messages: "הודעות משימה",
  org_person_tasks: "משימות על אנשי הארגון",
  org_person_task_targets: "משימות על אנשי הארגון",
  meeting_rounds: "סבבי פגישות",
  meeting_round_drafts: "טיוטות סבב",
  advisor_field_days: "ימי שטח",
  profiles: "משתמשים",
  permission_settings: "הרשאות",
  user_permission_overrides: "הרשאות",
  organizations: "הגדרות הארגון",
  org_phones: "טלפונים של המשרד",
  calls_call_school_links: "שיוך שיחות",
  calls_agent_mappings: "שיוך קווי טלפון",
  gefen_program_catalog: "תוכניות גפן",
  gefen_supplier_orders: "הזמנות מקובץ ספקים",
  check_file_requests: "בקשות קבצים לבדיקה",
  attendance_entries: "נוכחות",
  school_directory_links: "קישור למאגר",
};
const METHOD_LABEL = { POST: "יצירה", PUT: "שמירה", PATCH: "עדכון", DELETE: "מחיקה" };
const CATEGORY_LABEL = {
  school_messages: "מייל/הודעה לבית ספר",
  advisor_calendars: "יומן Outlook של יועץ",
  user_invites: "מייל הזמנה למשתמש",
};

function time(ts) {
  return ts ? new Date(ts).toLocaleTimeString("he-IL", { timeZone: "Asia/Jerusalem", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}

function describe(row) {
  if (row.kind === "blocked_send") {
    const category = (row.path || "").split(":")[0];
    return `שליחה שנחסמה (לא אישרת): ${CATEGORY_LABEL[category] || category}`;
  }
  const areas = [...new Set((row.tables || []).map(t => TABLE_LABEL[t] || t))];
  return `${METHOD_LABEL[row.method] || row.method}: ${areas.join(", ") || "—"}`;
}

// The actions of one support-mode visit (ניהול מערכת → ארגונים → "פירוט").
export default function SupportVisitActionsModal({ visit, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    axios.get(`/signup/support/visits/${visit.visit_id}/actions`)
      .then(r => setData(r.data))
      .catch(() => setError("טעינת הפירוט נכשלה — נסה שוב"));
  }, [visit.visit_id]);

  return createPortal(
    <div dir="rtl" className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4"
         onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="support-visit-title" onKeyDown={handleKeyDown}
           className="bg-white rounded-2xl shadow-xl w-full max-w-3xl max-h-[85vh] flex flex-col">
        <div className="flex items-start justify-between gap-4 p-5 border-b border-slate-100">
          <div>
            <h2 id="support-visit-title" className="text-lg font-bold text-slate-800">
              מה נעשה בביקור ב{visit.org_name || "ארגון"}
            </h2>
            <p className="text-sm text-slate-500 mt-0.5">
              {new Date(visit.entered_at).toLocaleString("he-IL", { timeZone: "Asia/Jerusalem", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" })}
              {" · "}רק פעולות ששינו משהו אצל הארגון, ושליחות שנחסמו
            </p>
          </div>
          <button type="button" onClick={onClose} aria-label="סגור את הפירוט"
                  className="text-slate-400 hover:text-slate-700 text-xl leading-none px-1">
            <span aria-hidden="true">✕</span>
          </button>
        </div>
        <div className="overflow-y-auto p-5">
          {error ? (
            <p role="alert" className="text-sm text-red-600">{error}</p>
          ) : data === null ? (
            <div role="status" aria-label="טוען פירוט" className="text-sm text-slate-400 py-6">טוען...</div>
          ) : data.actions.length === 0 ? (
            <p className="text-sm text-slate-500 py-6">בביקור הזה רק צפית — לא שונה שום דבר אצל הארגון.</p>
          ) : (
            <>
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-slate-500 text-right border-b border-slate-100">
                    <th scope="col" className="py-2 font-medium w-20">שעה</th>
                    <th scope="col" className="py-2 font-medium">מה נעשה</th>
                    <th scope="col" className="py-2 font-medium">בית ספר</th>
                  </tr>
                </thead>
                <tbody>
                  {data.actions.map(r => (
                    <tr key={r.id} className="border-b border-slate-50 align-top">
                      <td className="py-1.5 text-slate-600 whitespace-nowrap">{time(r.created_at)}</td>
                      <td className="py-1.5">
                        <span className={r.kind === "blocked_send" ? "text-red-700" : "text-slate-800"}>{describe(r)}</span>
                        {r.kind === "action" && r.status_code >= 400 && (
                          <span className="text-xs text-amber-700 mr-1">(הסתיים בשגיאה {r.status_code})</span>
                        )}
                        {r.kind === "action" && (
                          <div className="text-[11px] text-slate-400 font-mono break-all" dir="ltr">{r.path}</div>
                        )}
                      </td>
                      <td className="py-1.5 text-slate-700">{r.school_name || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.truncated && <p className="text-xs text-slate-500 mt-3">מוצגות 2,000 הפעולות הראשונות של הביקור.</p>}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
