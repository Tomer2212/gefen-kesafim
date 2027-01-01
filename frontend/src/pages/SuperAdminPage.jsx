import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import axios from "axios";
import Sidebar from "../components/Sidebar";
import { useFocusTrap } from "../hooks/useFocusTrap";
import PlatformUsagePanel from "../components/PlatformUsagePanel";
import DirectoryAdminPanel from "../components/DirectoryAdminPanel";
import SupportOrgsPanel from "../components/SupportOrgsPanel";
import SupportErrorsPanel from "../components/SupportErrorsPanel";
import { enterSupportOrg } from "../lib/supportMode";

const STATUS_LABEL = { pending: "ממתין", approved: "אושר", rejected: "נדחה" };
const BUSINESS_TYPE_LABEL = { osek_patur: "עוסק פטור", osek_murshe: "עוסק מורשה", company: 'חברה בע"מ' };
const STATUS_CLASS = {
  pending: "bg-amber-50 text-amber-700 border border-amber-200",
  approved: "bg-green-50 text-green-700 border border-green-200",
  rejected: "bg-red-50 text-red-700 border border-red-200",
};

function RejectModal({ req, onClose, onRejected }) {
  const [note, setNote] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleReject() {
    setLoading(true);
    try {
      await axios.post(`/signup/requests/${req.id}/reject`, { reviewer_note: note || null });
      onRejected(req.id);
      onClose();
    } catch {
      // silent
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(0,0,0,0.45)" }} dir="rtl">
      <div className="bg-white rounded-2xl shadow-2xl w-full max-w-sm p-6">
        <h2 className="text-base font-semibold text-slate-800 mb-1">דחיית הבקשה</h2>
        <p className="text-sm text-slate-500 mb-4">
          דחיית בקשה של <span className="font-medium text-slate-700">{req.org_name}</span>
        </p>
        <div className="flex flex-col gap-1.5 mb-4">
          <label htmlFor="reject-note" className="text-xs font-semibold text-slate-500">הערה (אופציונלי)</label>
          <textarea
            id="reject-note"
            rows={3}
            value={note}
            onChange={e => setNote(e.target.value)}
            placeholder="סיבת הדחייה — תישלח במייל למבקש"
            className="border border-slate-200 rounded-xl px-3 py-2 text-sm text-slate-800 resize-none focus:outline-none focus:ring-2 focus:ring-blue-200"
          />
        </div>
        <div className="flex gap-2">
          <button
            onClick={handleReject}
            disabled={loading}
            className="flex-1 py-2.5 rounded-xl text-sm font-semibold text-white transition-colors"
            style={{ background: "#ef4444" }}
          >
            {loading ? "שולח..." : "דחה את הבקשה"}
          </button>
          <button
            onClick={onClose}
            className="flex-1 py-2.5 rounded-xl text-sm font-medium text-slate-600 bg-slate-100 hover:bg-slate-200 transition-colors"
          >
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

function ApproveModal({ req, onClose, onApproved }) {
  const [trialDays, setTrialDays] = useState(14);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // null = not approved yet; true / false = approved, and whether the welcome email went out
  const [emailSent, setEmailSent] = useState(null);
  const { ref, handleKeyDown } = useFocusTrap(onClose);

  async function handleApprove() {
    setLoading(true);
    setError("");
    try {
      const res = await axios.post(`/signup/requests/${req.id}/approve`, { trial_days: trialDays });
      onApproved(req.id, res.data);
      setEmailSent(res.data?.welcome_email_sent !== false);
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "האישור נכשל — נסה שוב בעוד מספר שניות");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(0,0,0,0.45)" }} dir="rtl">
      <div ref={ref} onKeyDown={handleKeyDown} role="dialog" aria-modal="true" aria-labelledby="approve-title"
           className="bg-white rounded-2xl shadow-2xl w-full max-w-sm p-6">
        <h2 id="approve-title" className="text-base font-semibold text-slate-800 mb-1">אישור בקשה</h2>
        {emailSent === null ? (
          <>
            <p className="text-sm text-slate-500 mb-4">
              אישור בקשה של <span className="font-medium text-slate-700">{req.org_name}</span>
            </p>
            <div className="flex flex-col gap-1.5 mb-4">
              <label htmlFor="trial-days" className="text-xs font-semibold text-slate-500">ימי ניסיון</label>
              <input
                id="trial-days"
                type="number"
                min={1}
                max={365}
                value={trialDays}
                onChange={e => setTrialDays(Number(e.target.value))}
                className="border border-slate-200 rounded-xl px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-200"
                dir="ltr"
              />
            </div>
            {error && <p role="alert" className="text-sm text-red-600 mb-3">{error}</p>}
            <div className="flex gap-2">
              <button
                onClick={handleApprove}
                disabled={loading}
                className="flex-1 py-2.5 rounded-xl text-sm font-semibold text-white transition-colors"
                style={{ background: "#0070F3" }}
              >
                {loading ? "מאשר..." : "אשר ושלח הזמנה"}
              </button>
              <button
                onClick={onClose}
                className="flex-1 py-2.5 rounded-xl text-sm font-medium text-slate-600 bg-slate-100 hover:bg-slate-200 transition-colors"
              >
                ביטול
              </button>
            </div>
          </>
        ) : (
          <>
            {emailSent ? (
              <p role="status" className="text-sm text-emerald-700 mb-4">
                ✓ הבקשה אושרה, ומייל ברכה עם קישור לבחירת סיסמה נשלח אל <span dir="ltr">{req.owner_email}</span>.
              </p>
            ) : (
              <p role="alert" className="text-sm text-amber-700 mb-4">
                הבקשה אושרה והארגון נוצר, אבל <strong>מייל הברכה לא נשלח</strong>.
                אפשר לשלוח אותו שוב בכפתור "שלח שוב מייל ברכה" בכרטיס הבקשה.
              </p>
            )}
            <button
              onClick={onClose}
              className="w-full py-2.5 rounded-xl text-sm font-medium text-slate-600 bg-slate-100 hover:bg-slate-200 transition-colors"
            >
              סגור
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function EditTrialModal({ req, onClose, onUpdated }) {
  const currentTrialEnds = req.org_trial_ends_at ? new Date(req.org_trial_ends_at) : null;
  const daysRemaining = currentTrialEnds
    ? Math.ceil((currentTrialEnds.getTime() - Date.now()) / 86400000)
    : null;
  const [trialDays, setTrialDays] = useState(daysRemaining != null && daysRemaining > 0 ? daysRemaining : 14);
  const [loading, setLoading] = useState(false);

  async function handleUpdate() {
    setLoading(true);
    try {
      const res = await axios.patch(`/signup/orgs/${req.org_id}/trial`, { trial_days: trialDays });
      onUpdated(req.id, res.data.trial_ends_at);
      onClose();
    } catch {
      // silent
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(0,0,0,0.45)" }} dir="rtl">
      <div className="bg-white rounded-2xl shadow-2xl w-full max-w-sm p-6">
        <h2 className="text-base font-semibold text-slate-800 mb-1">עדכון ימי ניסיון</h2>
        <p className="text-sm text-slate-500 mb-4">
          <span className="font-medium text-slate-700">{req.org_name}</span>
        </p>
        {currentTrialEnds && (
          <div className="bg-slate-50 rounded-xl px-3 py-2.5 mb-4 text-sm flex items-center gap-2">
            <span className="text-slate-500">תוקף נוכחי:</span>
            <span className="font-medium text-slate-700">
              {currentTrialEnds.toLocaleDateString("he-IL", { day: "numeric", month: "long", year: "numeric" })}
            </span>
            {daysRemaining != null && (
              <span className={`text-xs font-semibold ${daysRemaining > 0 ? "text-green-600" : "text-red-500"}`}>
                ({daysRemaining > 0 ? `עוד ${daysRemaining} ימים` : `פג לפני ${Math.abs(daysRemaining)} ימים`})
              </span>
            )}
          </div>
        )}
        <div className="flex flex-col gap-1.5 mb-5">
          <label htmlFor="edit-trial-days" className="text-xs font-semibold text-slate-500">ימי ניסיון חדשים מהיום</label>
          <input
            id="edit-trial-days"
            type="number"
            min={1}
            max={3650}
            value={trialDays}
            onChange={e => setTrialDays(Number(e.target.value))}
            className="border border-slate-200 rounded-xl px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-200"
            dir="ltr"
          />
        </div>
        <div className="flex gap-2">
          <button
            onClick={handleUpdate}
            disabled={loading}
            className="flex-1 py-2.5 rounded-xl text-sm font-semibold text-white transition-colors"
            style={{ background: "#0070F3" }}
          >
            {loading ? "מעדכן..." : "עדכן ימי ניסיון"}
          </button>
          <button
            onClick={onClose}
            className="flex-1 py-2.5 rounded-xl text-sm font-medium text-slate-600 bg-slate-100 hover:bg-slate-200 transition-colors"
          >
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

function DeleteOrgModal({ req, onClose, onDeleted }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");
  const hasOrg = !!req.org_id;

  async function handleDelete() {
    setConfirming(true);
    setError("");
    try {
      const res = await axios.delete(`/signup/requests/${req.id}`);
      onDeleted(req, res.data);
      onClose();
    } catch (err) {
      setError(err?.response?.data?.detail || "שגיאה במחיקה — נסה שוב");
    } finally {
      setConfirming(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
      dir="rtl"
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="delete-org-modal-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-sm p-6 flex flex-col gap-4"
      >
        <div>
          <h2 id="delete-org-modal-title" className="text-base font-semibold text-slate-800">מחיקת ארגון</h2>
          <p className="text-sm text-slate-500 mt-0.5">{req.org_name}</p>
        </div>
        <p className="text-sm text-slate-600 leading-relaxed">
          {hasOrg
            ? "פעולה זו בלתי הפיכה ותמחק לצמיתות את הארגון, את כל בתי הספר שלו, כל ההיסטוריה, וכל המשתמשים שלו (כולל חשבונות ההתחברות שלהם)."
            : "הבקשה הזו תימחק לצמיתות."}
        </p>
        {error && <p role="alert" className="text-sm text-red-600 font-medium">{error}</p>}
        <div className="flex gap-2">
          <button
            onClick={handleDelete}
            disabled={confirming}
            className="flex-1 py-2.5 rounded-xl text-sm font-semibold text-white transition-colors disabled:opacity-60"
            style={{ background: "#dc2626" }}
          >
            {confirming ? "מוחק..." : "מחק בכל זאת"}
          </button>
          <button
            onClick={onClose}
            disabled={confirming}
            className="flex-1 py-2.5 rounded-xl text-sm font-medium text-slate-600 bg-slate-100 hover:bg-slate-200 transition-colors"
          >
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

export default function SuperAdminPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = ["usage", "directory", "orgs", "errors"].includes(searchParams.get("tab")) ? searchParams.get("tab") : "requests";
  const [user, setUser] = useState(null);
  const [requests, setRequests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [approveTarget, setApproveTarget] = useState(null);
  const [rejectTarget, setRejectTarget] = useState(null);
  const [editTrialTarget, setEditTrialTarget] = useState(null);
  const [activating, setActivating] = useState(null);
  const [openDotsId, setOpenDotsId] = useState(null);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const dotsMenuRef = useRef(null);

  useEffect(() => {
    if (!openDotsId) return;
    function handleOutsideClick(e) {
      if (dotsMenuRef.current && !dotsMenuRef.current.contains(e.target)) {
        setOpenDotsId(null);
      }
    }
    document.addEventListener("mousedown", handleOutsideClick);
    return () => document.removeEventListener("mousedown", handleOutsideClick);
  }, [openDotsId]);

  useEffect(() => {
    async function load() {
      try {
        const meRes = await axios.get("/schools/users/me");
        if (!meRes.data.is_superadmin) {
          navigate("/", { replace: true });
          return;
        }
        setUser(meRes.data);
        const reqRes = await axios.get("/signup/requests");
        setRequests(reqRes.data);
      } catch {
        navigate("/", { replace: true });
      } finally {
        setLoading(false);
      }
    }
    load();
  }, [navigate]);

  function handleApproved(id, data) {
    setRequests(prev => prev.map(r => r.id === id
      ? { ...r, status: "approved", org_id: data?.org_id || r.org_id, owner_status: "pending" }
      : r));
  }

  // "שלח שוב מייל ברכה" — for an approved owner who hasn't chosen a password yet.
  const [resendState, setResendState] = useState({}); // {req_id: "sending" | "sent" | error text}
  async function handleResendWelcome(req) {
    setResendState(prev => ({ ...prev, [req.id]: "sending" }));
    try {
      const res = await axios.post(`/signup/requests/${req.id}/resend-welcome`);
      setResendState(prev => ({ ...prev, [req.id]: res.data?.welcome_email_sent ? "sent" : "המייל לא נשלח — נסה שוב בעוד כמה דקות" }));
    } catch (err) {
      const detail = err.response?.data?.detail;
      setResendState(prev => ({ ...prev, [req.id]: typeof detail === "string" ? detail : "השליחה נכשלה — נסה שוב" }));
    }
  }

  function handleRejected(id) {
    setRequests(prev => prev.map(r => r.id === id ? { ...r, status: "rejected" } : r));
  }

  function handleTrialUpdated(id, newTrialEndsAt) {
    setRequests(prev => prev.map(r =>
      r.id === id ? { ...r, org_trial_ends_at: newTrialEndsAt, org_subscription_status: "trial" } : r
    ));
  }

  function handleDeleted(req, result) {
    if (result?.deleted_org && req.org_id) {
      setRequests(prev => prev.filter(r => r.org_id !== req.org_id));
    } else {
      setRequests(prev => prev.filter(r => r.id !== req.id));
    }
  }

  async function handleActivate(orgId) {
    setActivating(orgId);
    try {
      await axios.post(`/signup/orgs/${orgId}/activate`);
      // Refresh to update subscription status shown
    } catch {
      // silent
    } finally {
      setActivating(null);
    }
  }

  const sidebarWidth = 240;

  return (
    <div dir="rtl" className="min-h-screen bg-slate-50 flex">
      <Sidebar dark />
      <main
        className="flex-1 flex flex-col min-h-screen"
        style={{ marginRight: sidebarWidth }}
      >
        <div className="px-8 py-8 max-w-5xl w-full mx-auto">
          <h1 className="text-2xl font-bold text-slate-800 mb-1">ניהול מערכת</h1>
          <div role="tablist" aria-label="אזורי ניהול מערכת" className="flex gap-1 mb-8 mt-3 border-b border-slate-200">
            {[["requests", "בקשות הרשמה"], ["orgs", "ארגונים"], ["errors", "תקלות"], ["usage", "שימוש ומכסות"], ["directory", "מאגר בתי ספר"]].map(([key, label]) => (
              <button
                key={key}
                role="tab"
                aria-selected={tab === key}
                onClick={() => setSearchParams(key === "requests" ? {} : { tab: key }, { replace: true })}
                className={`px-4 py-2 text-sm font-semibold -mb-px border-b-2 transition-colors ${tab === key ? "border-blue-500 text-blue-600" : "border-transparent text-slate-500 hover:text-slate-700"}`}
              >
                {label}
              </button>
            ))}
          </div>

          {loading ? (
            <div role="status" aria-label="טוען נתונים" className="flex items-center justify-center py-20">
              <span aria-hidden="true" className="w-8 h-8 border-3 border-blue-200 border-t-blue-500 rounded-full inline-block" style={{ animation: "spin 0.8s linear infinite", borderWidth: 3 }} />
            </div>
          ) : tab === "errors" ? (
            <SupportErrorsPanel />
          ) : tab === "usage" ? (
            <PlatformUsagePanel />
          ) : tab === "directory" ? (
            <DirectoryAdminPanel />
          ) : tab === "orgs" ? (
            <SupportOrgsPanel />
          ) : requests.length === 0 ? (
            <div className="text-center py-20 text-slate-400 text-sm">אין בקשות הרשמה עדיין</div>
          ) : (
            <div className="flex flex-col gap-3">
              {requests.map(req => (
                <div key={req.id} className="bg-white rounded-2xl border border-slate-100 shadow-sm p-5">
                  <div className="flex items-start justify-between gap-4 flex-wrap">
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-3 mb-2">
                        {req.org_id && req.status === "approved" ? (
                          <button type="button" onClick={() => enterSupportOrg(req.org_id).catch(() => {})}
                                  title="כניסה לארגון במצב תמיכה (הארגון לא מקבל על כך שום התראה)"
                                  className="text-base font-bold text-slate-800 hover:text-blue-600 hover:underline text-right">
                            {req.org_name}
                          </button>
                        ) : (
                          <span className="text-base font-bold text-slate-800">{req.org_name}</span>
                        )}
                        <span className={`text-xs font-semibold px-2 py-0.5 rounded-full ${STATUS_CLASS[req.status] || ""}`}>
                          {STATUS_LABEL[req.status] || req.status}
                        </span>
                      </div>
                      <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm text-slate-600">
                        <span><span className="font-medium text-slate-500">שם בעלים:</span> {req.owner_name}</span>
                        <span><span className="font-medium text-slate-500">מספר עוסק:</span> {req.business_number}</span>
                        <span><span className="font-medium text-slate-500">סוג עוסק:</span> {BUSINESS_TYPE_LABEL[req.business_type] || "—"}</span>
                        <span><span className="font-medium text-slate-500">מייל:</span> {req.owner_email}</span>
                        {req.org_email && req.org_email !== req.owner_email && (
                          <span><span className="font-medium text-slate-500">מייל הארגון:</span> {req.org_email}</span>
                        )}
                        <span><span className="font-medium text-slate-500">טלפון:</span> {req.owner_phone || "—"}</span>
                      </div>
                      <p className="text-xs text-slate-400 mt-2">
                        התקבל: {new Date(req.created_at).toLocaleDateString("he-IL", { day: "numeric", month: "long", year: "numeric" })}
                      </p>
                      {req.status === "approved" && req.org_trial_ends_at && req.org_subscription_status === "trial" && (
                        <p className="text-xs text-amber-600 mt-0.5 font-medium">
                          ניסיון עד: {new Date(req.org_trial_ends_at).toLocaleDateString("he-IL", { day: "numeric", month: "long", year: "numeric" })}
                          {(() => { const d = Math.ceil((new Date(req.org_trial_ends_at).getTime() - Date.now()) / 86400000); return d > 0 ? ` (עוד ${d} ימים)` : ` (פג לפני ${Math.abs(d)} ימים)`; })()}
                        </p>
                      )}
                      {req.status === "approved" && req.org_subscription_status === "active" && (
                        <p className="text-xs text-green-600 mt-0.5 font-medium">מנוי פעיל ✓</p>
                      )}
                      {req.status === "approved" && req.owner_status === "pending" && (
                        <div className="flex items-center gap-2 flex-wrap mt-2">
                          <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 border border-amber-200">
                            הבעלים עוד לא בחר סיסמה ולא נכנס למערכת
                          </span>
                          <button
                            type="button"
                            onClick={() => handleResendWelcome(req)}
                            disabled={resendState[req.id] === "sending"}
                            className="text-xs font-semibold text-blue-600 hover:underline disabled:opacity-50"
                          >
                            {resendState[req.id] === "sending" ? "שולח..." : "שלח שוב מייל ברכה"}
                          </button>
                          {resendState[req.id] === "sent" && (
                            <span role="status" className="text-xs text-emerald-700">✓ נשלח מייל חדש</span>
                          )}
                          {resendState[req.id] && !["sending", "sent"].includes(resendState[req.id]) && (
                            <span role="alert" className="text-xs text-red-600">{resendState[req.id]}</span>
                          )}
                        </div>
                      )}
                    </div>

                    <div className="flex items-center gap-2 flex-shrink-0">
                      {req.status === "pending" && (
                        <div className="flex gap-2">
                          <button
                            onClick={() => setApproveTarget(req)}
                            className="px-4 py-2 rounded-xl text-sm font-semibold text-white transition-colors"
                            style={{ background: "#0070F3" }}
                          >
                            אשר
                          </button>
                          <button
                            onClick={() => setRejectTarget(req)}
                            className="px-4 py-2 rounded-xl text-sm font-semibold text-red-600 bg-red-50 hover:bg-red-100 transition-colors border border-red-200"
                          >
                            דחה
                          </button>
                        </div>
                      )}

                      {req.status === "approved" && (
                        <div className="flex gap-2">
                          {req.org_id && (
                            <button
                              onClick={() => setEditTrialTarget(req)}
                              aria-label="עדכן ימי ניסיון"
                              className="px-4 py-2 rounded-xl text-sm font-semibold text-blue-600 bg-blue-50 hover:bg-blue-100 transition-colors border border-blue-200"
                            >
                              עדכן ימי ניסיון
                            </button>
                          )}
                          <button
                            onClick={() => handleActivate(req.org_id)}
                            disabled={activating === req.org_id}
                            className="px-4 py-2 rounded-xl text-sm font-semibold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 transition-colors border border-emerald-200"
                          >
                            {activating === req.org_id ? "מעדכן..." : "שדרג למנוי פעיל"}
                          </button>
                        </div>
                      )}

                      <div className="relative" ref={openDotsId === req.id ? dotsMenuRef : null}>
                        <button
                          type="button"
                          onClick={() => setOpenDotsId(o => (o === req.id ? null : req.id))}
                          className="p-1.5 rounded-lg hover:bg-slate-100 transition-colors text-slate-400"
                          aria-label="אפשרויות נוספות"
                          aria-expanded={openDotsId === req.id}
                        >
                          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                            <circle cx="12" cy="5" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="12" cy="19" r="1.5"/>
                          </svg>
                        </button>
                        {openDotsId === req.id && (
                          <div className="absolute left-0 top-full mt-1 z-20 bg-white rounded-xl py-1 shadow-lg border border-slate-100" style={{ minWidth: 140 }} dir="rtl">
                            <button
                              type="button"
                              onClick={() => { setDeleteTarget(req); setOpenDotsId(null); }}
                              className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-red-500 hover:bg-red-50 text-right transition-colors"
                            >
                              מחק ארגון
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>

                  {req.reviewer_note && (
                    <div className="mt-3 pt-3 border-t border-slate-50 text-xs text-slate-500">
                      <span className="font-medium">הערה:</span> {req.reviewer_note}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </main>

      {approveTarget && (
        <ApproveModal
          req={approveTarget}
          onClose={() => setApproveTarget(null)}
          onApproved={handleApproved}
        />
      )}
      {rejectTarget && (
        <RejectModal
          req={rejectTarget}
          onClose={() => setRejectTarget(null)}
          onRejected={handleRejected}
        />
      )}
      {editTrialTarget && (
        <EditTrialModal
          req={editTrialTarget}
          onClose={() => setEditTrialTarget(null)}
          onUpdated={handleTrialUpdated}
        />
      )}
      {deleteTarget && (
        <DeleteOrgModal
          req={deleteTarget}
          onClose={() => setDeleteTarget(null)}
          onDeleted={handleDeleted}
        />
      )}
    </div>
  );
}
