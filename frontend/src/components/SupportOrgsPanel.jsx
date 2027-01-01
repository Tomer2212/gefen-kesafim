import { useEffect, useMemo, useState } from "react";
import axios from "axios";
import { enterSupportOrg, getSupportOrg } from "../lib/supportMode";
import SupportVisitActionsModal from "./SupportVisitActionsModal";

const SUB_LABEL = { trial: "ניסיון", active: "מנוי פעיל", expired: "פג תוקף", cancelled: "בוטל" };

function fmt(ts) {
  if (!ts) return "";
  return new Date(ts).toLocaleString("he-IL", { timeZone: "Asia/Jerusalem", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" });
}

// ניהול מערכת → "ארגונים": entering any org as its owner (support mode — backend/support_mode.py)
// + the superadmin's private log of entries and actions. The orgs never see any of it.
export default function SupportOrgsPanel() {
  const [orgs, setOrgs] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [entering, setEntering] = useState(null);
  const current = getSupportOrg();

  useEffect(() => {
    axios.get("/signup/support/orgs").then(r => setOrgs(r.data || []))
      .catch(() => { setOrgs([]); setError("טעינת רשימת הארגונים נכשלה"); });
  }, []);

  const shown = useMemo(() => {
    const q = query.trim();
    return (orgs || []).filter(o => !q || (o.name || "").includes(q) || (o.owner_name || "").includes(q));
  }, [orgs, query]);

  async function enter(org) {
    setEntering(org.id);
    setError("");
    try {
      await enterSupportOrg(org.id);
    } catch (err) {
      setEntering(null);
      setError(err.response?.data?.detail || "הכניסה לארגון נכשלה");
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="support-orgs-title" className="bg-white rounded-2xl border border-slate-100 shadow-sm p-5">
        <h2 id="support-orgs-title" className="text-base font-bold text-slate-800">כניסה לארגון</h2>
        <p className="text-sm text-slate-500 mt-1 mb-4">
          לחיצה על שם ארגון פותחת אותו כמו אצל הבעלים שלו — לתמיכה, לתחזוקה ולהטמעה.
          הכניסה לא שולחת לארגון שום התראה, צפייה לא שומרת אצלם כלום, וכל שינוי שתעשה יופיע אצלם כ"מערכת".
          לפני כל פעולה שעלולה לשלוח משהו החוצה (מייל לבית ספר, יומן של יועץ, הזמנת משתמש) תתבקש לאשר.
        </p>
        <label htmlFor="support-org-search" className="sr-only">חיפוש ארגון</label>
        <input id="support-org-search" type="search" value={query} onChange={e => setQuery(e.target.value)}
               placeholder="חיפוש לפי שם ארגון או בעלים"
               className="w-full max-w-sm border border-slate-200 rounded-lg px-3 py-2 text-sm mb-3" />
        {error && <p role="alert" className="text-sm text-red-600 mb-2">{error}</p>}
        {orgs === null ? (
          <div role="status" aria-label="טוען ארגונים" className="text-sm text-slate-400 py-6">טוען...</div>
        ) : shown.length === 0 ? (
          <p className="text-sm text-slate-400 py-6">לא נמצאו ארגונים</p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-slate-500 text-right border-b border-slate-100">
                <th scope="col" className="py-2 font-medium">ארגון</th>
                <th scope="col" className="py-2 font-medium">בעלים</th>
                <th scope="col" className="py-2 font-medium">מנוי</th>
                <th scope="col" className="py-2 font-medium">בתי ספר</th>
                <th scope="col" className="py-2 font-medium">משתמשים</th>
              </tr>
            </thead>
            <tbody>
              {shown.map(o => (
                <tr key={o.id} className="border-b border-slate-50">
                  <td className="py-2">
                    <button type="button" onClick={() => enter(o)} disabled={entering !== null}
                            className="font-semibold text-blue-600 hover:underline disabled:opacity-60 text-right">
                      {entering === o.id ? "נכנס..." : (o.name || "(ללא שם)")}
                    </button>
                    {current?.org_id === o.id && <span className="text-xs text-red-600 mr-2">(אתה בתוכו עכשיו)</span>}
                  </td>
                  <td className="py-2 text-slate-600">{o.owner_name || "—"}</td>
                  <td className="py-2 text-slate-600">{SUB_LABEL[o.subscription_status] || o.subscription_status || "—"}</td>
                  <td className="py-2 text-slate-600">{o.school_count ?? "—"}</td>
                  <td className="py-2 text-slate-600">{o.user_count ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <SupportVisitsLog />
    </div>
  );
}

function duration(from, to) {
  const minutes = Math.max(0, Math.round((new Date(to) - new Date(from)) / 60000));
  if (minutes < 1) return "פחות מדקה";
  if (minutes < 60) return `${minutes} דק'`;
  return `${Math.floor(minutes / 60)} שע' ${minutes % 60} דק'`;
}

// The superadmin's private log: one row per visit, 50 at a time; "פירוט" opens its actions.
// Paged on the server, so the table never grows past what was asked for (no virtualization needed).
function SupportVisitsLog() {
  const [visits, setVisits] = useState(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(null);

  async function load(before) {
    const r = await axios.get("/signup/support/visits", before ? { params: { before } } : undefined);
    setHasMore(!!r.data.has_more);
    return r.data.visits || [];
  }

  useEffect(() => {
    load().then(setVisits).catch(() => { setVisits([]); setError("טעינת היומן נכשלה"); });
  }, []);

  async function loadMore() {
    setLoadingMore(true);
    try {
      const more = await load(visits[visits.length - 1].entered_at);
      setVisits(prev => [...prev, ...more]);
    } catch {
      setError("טעינת הביקורים הקודמים נכשלה");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <section aria-labelledby="support-log-title" className="bg-white rounded-2xl border border-slate-100 shadow-sm p-5">
      <h2 id="support-log-title" className="text-base font-bold text-slate-800">היומן הפרטי שלך</h2>
      <p className="text-sm text-slate-500 mt-1 mb-4">
        שורה לכל כניסה לארגון. "פעולות" = מה שבאמת שינה משהו אצל הארגון (צפייה לא נרשמת). רק אתה רואה את היומן הזה.
      </p>
      {error && <p role="alert" className="text-sm text-red-600 mb-2">{error}</p>}
      {visits === null ? (
        <div role="status" aria-label="טוען יומן" className="text-sm text-slate-400 py-4">טוען...</div>
      ) : visits.length === 0 ? (
        <p className="text-sm text-slate-400 py-4">עדיין לא נכנסת לאף ארגון</p>
      ) : (
        <>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-slate-500 text-right border-b border-slate-100">
                <th scope="col" className="py-2 font-medium">מתי נכנסת</th>
                <th scope="col" className="py-2 font-medium">ארגון</th>
                <th scope="col" className="py-2 font-medium">כמה זמן</th>
                <th scope="col" className="py-2 font-medium">פעולות</th>
                <th scope="col" className="py-2 font-medium">שליחות שנחסמו</th>
              </tr>
            </thead>
            <tbody>
              {visits.map(v => (
                <tr key={v.visit_id} className="border-b border-slate-50 align-top">
                  <td className="py-1.5 text-slate-600 whitespace-nowrap">{fmt(v.entered_at)}</td>
                  <td className="py-1.5 text-slate-700">{v.org_name || "—"}</td>
                  <td className="py-1.5 text-slate-600">
                    {v.exited_at ? duration(v.entered_at, v.exited_at) : (
                      <span title="הלשונית נסגרה או שעדיין אתה בפנים">
                        לא נרשמה יציאה{v.last_action_at ? ` · פעולה אחרונה ${fmt(v.last_action_at)}` : ""}
                      </span>
                    )}
                  </td>
                  <td className="py-1.5">
                    {v.action_count || v.blocked_count ? (
                      <button type="button" onClick={() => setOpen(v)}
                              className="text-blue-600 hover:underline font-semibold">
                        {v.action_count} · פירוט
                      </button>
                    ) : <span className="text-slate-400">0 — רק צפייה</span>}
                  </td>
                  <td className={`py-1.5 ${v.blocked_count ? "text-red-700 font-semibold" : "text-slate-400"}`}>
                    {v.blocked_count || 0}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {hasMore && (
            <button type="button" onClick={loadMore} disabled={loadingMore}
                    className="mt-3 text-sm font-semibold text-blue-600 hover:underline disabled:opacity-60">
              {loadingMore ? "טוען..." : "הצג ביקורים קודמים"}
            </button>
          )}
        </>
      )}
      {open && <SupportVisitActionsModal visit={open} onClose={() => setOpen(null)} />}
    </section>
  );
}
