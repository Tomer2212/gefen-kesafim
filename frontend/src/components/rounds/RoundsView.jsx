import { useEffect, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import axios from "axios";
import RoundSetupScreen from "./RoundSetupScreen";
import RoundDashboard from "./RoundDashboard";
import { formatDateDMY } from "../tasks/taskShared";
import { requirementLabel } from "./roundsShared";

function DeleteDraftDialog({ draft, onDelete, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="draft-delete-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-md p-6 flex flex-col gap-4 text-sm">
        <h2 id="draft-delete-title" className="text-lg font-bold text-slate-800">למחוק את הטיוטה "{draft.name || "סבב בלי שם"}"?</h2>
        <p className="text-slate-700">כל מה שמילאתם בה יימחק.</p>
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl border border-slate-300 text-slate-700 hover:bg-slate-50">ביטול</button>
          <button type="button" onClick={onDelete} className="px-4 py-2 rounded-xl bg-red-600 text-white">למחוק</button>
        </div>
      </div>
    </div>
  );
}

// "סבבי פגישות" view of the school-tasks tab: one card per round (numbers from the round's
// cached columns, refreshed every 5 minutes by the tasks-recompute-progress cron), opening into
// its dashboard. Owners/managers only, like the rest of the tasks area.
export default function RoundsView({ academicYear, openRoundId, setOpenRoundId, onRoundsChanged, guardRef = null, canManage = true }) {
  const [rounds, setRounds] = useState([]);
  const [loading, setLoading] = useState(true);
  const [setup, setSetup] = useState(null); // {draft} — the screen is open (draft = null for a new round)
  const [drafts, setDrafts] = useState([]);
  const [draftsFailed, setDraftsFailed] = useState(false);
  const [draftError, setDraftError] = useState("");
  const [deleting, setDeleting] = useState(null);
  // A failed load must never read as "no rounds" (e.g. while a deploy is still switching over).
  const [loadFailed, setLoadFailed] = useState(false);

  function load() {
    axios.get("/rounds/", { params: { academic_year: academicYear } })
      .then(r => { setRounds(r.data || []); setLoadFailed(false); onRoundsChanged?.(r.data || []); })
      .catch(() => setLoadFailed(true))
      .finally(() => setLoading(false));
    axios.get("/rounds/drafts", { params: { academic_year: academicYear } })
      .then(r => { setDrafts(r.data || []); setDraftsFailed(false); })
      .catch(() => setDraftsFailed(true));
  }

  async function openDraft(id) {
    setDraftError("");
    try {
      const r = await axios.get(`/rounds/drafts/${id}`);
      setSetup({ draft: r.data });
    } catch (e) {
      setDraftError(e.response?.status === 404 ? "הטיוטה כבר לא קיימת. ייתכן שמישהו מחק אותה או יצר ממנה סבב." : "פתיחת הטיוטה נכשלה. נסו שוב.");
      load();
    }
  }

  async function deleteDraft() {
    const id = deleting.id;
    setDeleting(null);
    setDraftError("");
    try {
      await axios.delete(`/rounds/drafts/${id}`);
    } catch (e) {
      if (e.response?.status !== 404) setDraftError("מחיקת הטיוטה נכשלה. נסו שוב.");
    }
    load();
  }
  useEffect(() => { setLoading(true); load(); }, [academicYear]);

  if (openRoundId) {
    return <RoundDashboard guardRef={guardRef} roundId={openRoundId} onBack={() => { setOpenRoundId(null); load(); }} onChanged={load} />;
  }

  return (
    <div dir="rtl" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <p className="text-sm text-slate-500 max-w-2xl">
          סבב הוא מטרה לתקופה — למשל "פגישות דצמבר לכל בתי הספר הפעילים". הוא מראה מי כבר קבע, מי קיבל בקשה ומי עוד לא טופל, ומונע בקשות כפולות בין המשימות שבתוכו.
        </p>
        {canManage && <button type="button" onClick={() => setSetup({ draft: null })} className="btn-blue text-sm px-4 py-2">+ סבב פגישות חדש</button>}
      </div>
      {draftError && <p role="alert" className="text-sm text-red-700 bg-red-50 rounded-lg px-3 py-2">{draftError}</p>}
      {draftsFailed && <p role="alert" className="text-sm text-red-700 bg-red-50 rounded-lg px-3 py-2">טעינת הטיוטות נכשלה. הן לא נמחקו. <button type="button" onClick={load} className="underline font-medium">לנסות שוב</button></p>}
      {drafts.length > 0 && (
        <ul className="flex flex-col gap-2">
          {drafts.map(d => (
            <li key={d.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-amber-400 bg-amber-50 px-4 py-3">
              <span>
                <span className="block font-bold text-slate-800">טיוטה: {d.name || "סבב בלי שם"}</span>
                <span className="block text-sm text-slate-700">
                  עוד לא נוצר סבב, ושום דבר לא נשלח. נשמרה ב־<bdi>{new Date(d.updated_at).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" })}</bdi>{d.updated_by_name && ` על ידי ${d.updated_by_name}`}.
                </span>
              </span>
              {canManage && <span className="flex gap-2">
                <button type="button" onClick={() => openDraft(d.id)} className="btn-blue text-sm px-4 py-2">להמשיך</button>
                <button type="button" onClick={() => setDeleting(d)} aria-label={`מחיקת הטיוטה ${d.name || "סבב בלי שם"}`} className="text-sm px-4 py-2 rounded-xl border border-slate-300 bg-white text-slate-700 hover:bg-slate-50">למחוק</button>
              </span>}
            </li>
          ))}
        </ul>
      )}
      {loading ? (
        <div role="status" aria-label="טוען סבבים" className="text-sm text-slate-400">טוען...</div>
      ) : loadFailed ? (
        <p role="alert" className="text-sm text-red-700 bg-red-50 rounded-xl px-4 py-6 text-center">
          טעינת הסבבים נכשלה — הסבבים שלך לא נמחקו.{" "}
          <button type="button" onClick={() => { setLoading(true); load(); }} className="underline font-medium">נסו שוב</button>
        </p>
      ) : rounds.length === 0 ? (
        <p className="text-sm text-slate-500 bg-slate-50 rounded-xl px-4 py-6 text-center">עוד אין סבבים בשנה הזו.</p>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {rounds.map(r => {
            const pct = r.cached_required ? Math.round((r.cached_booked / r.cached_required) * 100) : 0;
            return (
              <li key={r.id}>
                <button type="button" onClick={() => setOpenRoundId(r.id)}
                  className="w-full text-right bg-white border border-slate-200 rounded-xl p-4 hover:border-blue-300 hover:shadow-sm flex flex-col gap-2">
                  <span className="flex items-center justify-between gap-2">
                    <span className="font-bold text-slate-800">{r.name}</span>
                    {r.status === "closed" && <span className="text-[11px] bg-slate-100 text-slate-500 rounded-full px-2 py-0.5">סגור</span>}
                  </span>
                  <span className="text-xs text-slate-500">
                    <bdi>{formatDateDMY(r.start_date)}</bdi>–<bdi>{formatDateDMY(r.end_date)}</bdi> · {requirementLabel(r.requirement, r.plan_mode)}
                  </span>
                  <span className="h-2 rounded-full bg-slate-100 overflow-hidden" aria-hidden="true">
                    <span className="block h-full bg-emerald-500" style={{ width: `${pct}%` }} />
                  </span>
                  <span className="text-xs text-slate-600">
                    {r.cached_booked}/{r.cached_required} פגישות נקבעו ({pct}%) · {r.cached_total_schools} בתי ספר
                    {r.cached_untouched > 0 && <> · <b>{r.cached_untouched}</b> טרם טופלו</>}
                    {" · "}{r.task_count || 0} משימות
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {deleting && <DeleteDraftDialog draft={deleting} onDelete={deleteDraft} onClose={() => setDeleting(null)} />}
      {setup && (
        <RoundSetupScreen
          key={setup.draft ? `${setup.draft.id}-${setup.draft.updated_at}` : "new"}
          initialAcademicYear={academicYear} draft={setup.draft} guardRef={guardRef} onOpenDraft={openDraft}
          onClose={() => { setSetup(null); load(); }}
          onCreated={(rnd) => { setSetup(null); load(); setOpenRoundId(rnd.id); }}
        />
      )}
    </div>
  );
}
