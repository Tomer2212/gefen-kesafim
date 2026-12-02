import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import GoalAutomationsModal from "./GoalAutomationsModal";
import { hasNoAccounts, logAccountDivision } from "../constants/gefenAccounts";

function formatGoalDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d.padStart(2, "0")}/${m.padStart(2, "0")}/${y.slice(2)}`;
}

function fmtPct(v, decimals = 2) {
  if (v == null) return "—";
  return (Number(v) * 100).toFixed(decimals) + "%";
}

export function GoalsTab({ accounts, schoolId, schoolStage, activeSubTab, academicYear, logs, logsLoading = false, canEditAutomations = false, onGoToInfo }) {
  // No "חשבונות במערכת גפן": the division is unknown, so goals can't be shown (the server
  // fills them from the latest check once accounts are saved).
  const noAccounts = hasNoAccounts(accounts, schoolStage);
  // An archive tab (account removed for this year, still holding its checks) is view-only.
  const readOnly = accounts.length >= 2 && !!accounts.find(a => a.division_type === activeSubTab)?.archived;
  // accounts = the school's Gefen accounts (one tab each); activeSubTab = the active one's division_type.
  const hasAccountTabs = accounts.length >= 2;
  const division = hasAccountTabs ? activeSubTab : (accounts[0]?.division_type || schoolStage);

  // Same account-filtering logic as ChecksTab, so the budget list here matches what "בדיקות" shows.
  const filteredLogs = useMemo(() => {
    if (!hasAccountTabs) return logs || [];
    return (logs || []).filter(log => logAccountDivision(log, accounts) === activeSubTab);
  }, [logs, accounts, hasAccountTabs, activeSubTab]);

  const budgets = useMemo(() => {
    const seen = new Set();
    const result = [];
    for (const log of filteredLogs) {
      const bs = log.summary?.tikhnun_result?.budgets;
      if (Array.isArray(bs)) {
        for (const b of bs) {
          if (b.name && !seen.has(b.name)) {
            seen.add(b.name);
            result.push(b.name);
          }
        }
      }
    }
    return result;
  }, [filteredLogs]);

  // Defaults to "גפן" (the same app-wide default used everywhere else — DashboardPage's
  // activeSummaryBudget, DEFAULT_BUDGET_TYPES) instead of "" — an empty budget_name here
  // silently diverged from what every other screen assumes for a school with no real
  // check/budget history yet, which made the dashboard's goal columns unable to find a
  // status saved from this tab for such schools.
  // chosenBudget = the user's pick from the budget pills; selectedBudget is derived from it
  // synchronously, so the first request already goes to a budget the checks actually have.
  // A state default + correcting effect sent a "גפן" request first, and when its response
  // arrived last it overwrote the real budget's goals (a school whose only budget is פל"ג
  // showed "גפן" toggles next to פל"ג percentages).
  const [chosenBudget, setSelectedBudget] = useState("גפן");
  const selectedBudget = budgets.includes(chosenBudget) ? chosenBudget : (budgets[0] || "גפן");
  const loadSeqRef = useRef(0);
  const [goals, setGoals] = useState([]);
  const [importantDates, setImportantDates] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [savingKey, setSavingKey] = useState(null);
  const [automationsOpen, setAutomationsOpen] = useState(false);

  // filteredLogs is ordered newest-first (same assumption ChecksTab/CompareChecksModal rely on) —
  // find the latest log that has tikhnun data for the currently selected budget.
  const latestBudgetOverview = useMemo(() => {
    for (const log of filteredLogs) {
      const bs = log.summary?.tikhnun_result?.budgets;
      const match = Array.isArray(bs) ? bs.find(b => b.name === selectedBudget) : null;
      if (match?.overview) return match.overview;
    }
    return null;
  }, [filteredLogs, selectedBudget]);

  const loadGoals = useCallback(({ withSpinner = true } = {}) => {
    const seq = ++loadSeqRef.current;
    // The budget comes from the logs: until they're loaded (a deep link straight to this tab,
    // or the previous year's logs right after switching year) it isn't known yet.
    if (logsLoading) return Promise.resolve();
    if (noAccounts || !division || !academicYear) { setGoals([]); setImportantDates([]); setLoading(false); return Promise.resolve(); }
    if (withSpinner) setLoading(true);
    setError("");
    return axios.get(`/schools/${schoolId}/goals`, {
      params: { division_type: division, budget_name: selectedBudget, academic_year: academicYear },
    })
      .then(r => {
        if (seq !== loadSeqRef.current) return; // a newer request (other budget/year/division) owns the screen
        setGoals(r.data?.goals || []);
        setImportantDates(r.data?.important_dates || []);
      })
      .catch(() => { if (seq === loadSeqRef.current) setError("שגיאה בטעינת היעדים"); })
      .finally(() => { if (seq === loadSeqRef.current) setLoading(false); });
  }, [schoolId, division, academicYear, selectedBudget, logsLoading, noAccounts]);

  useEffect(() => { loadGoals(); }, [loadGoals]);

  async function toggleMet(goal, met) {
    if (!division) return;
    const nextMet = goal.met === met ? null : met;
    setSavingKey(goal.key);
    setGoals(prev => prev.map(g => g.key === goal.key ? { ...g, met: nextMet } : g));
    try {
      await axios.patch(`/schools/${schoolId}/goals`, {
        division_type: division,
        budget_name: selectedBudget,
        goal_key: goal.key,
        academic_year: academicYear,
        met: nextMet,
      });
      // Refetch to pick up the server-written "הערות" audit line.
      await loadGoals({ withSpinner: false });
    } catch {
      setGoals(prev => prev.map(g => g.key === goal.key ? { ...g, met: goal.met } : g));
      setError("שגיאה בשמירת הסטטוס");
    } finally {
      setSavingKey(null);
    }
  }

  return (
    <fieldset dir="rtl" className="flex flex-col min-w-0" disabled={readOnly}>
      {readOnly && (
        <p className="text-xs text-slate-500 mb-2" role="note">לשונית ארכיון — חשבון זה אינו פעיל בשנת לימודים זו. היעדים מוצגים לצפייה בלבד.</p>
      )}
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-lg font-bold text-slate-900">יעדים</h2>
        {canEditAutomations && (
          <button
            type="button"
            onClick={() => setAutomationsOpen(true)}
            className="btn-ghost flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl font-medium"
          >
            <span aria-hidden="true">⚙️</span> אוטומציות
          </button>
        )}
      </div>

      {automationsOpen && <GoalAutomationsModal onClose={() => setAutomationsOpen(false)} />}

      {!noAccounts && budgets.length > 1 && (
        <div className="flex items-end border-b border-slate-200 mb-4 gap-1 flex-shrink-0">
          {budgets.map(bname => (
            <button
              key={bname}
              type="button"
              onClick={() => setSelectedBudget(bname)}
              className={`px-4 py-2.5 text-sm font-medium transition-all border-b-2 -mb-px whitespace-nowrap ${
                selectedBudget === bname
                  ? "border-blue-600 text-blue-600 font-semibold"
                  : "border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300"
              }`}
            >
              {bname}
            </button>
          ))}
        </div>
      )}

      {error && <p role="alert" className="text-sm text-red-600 mb-3">{error}</p>}

      {noAccounts ? (
        <div role="note" className="glass-card rounded-2xl border border-amber-200 bg-amber-50/60 p-6 text-sm text-slate-700 leading-relaxed">
          <p className="font-semibold text-slate-900 mb-1">לא הוגדרו לבית הספר חשבונות במערכת גפן</p>
          <p>
            כדי שנוכל להציג את היעדים, יש להגדיר את "חשבונות במערכת גפן" בלשונית "פרטי בית הספר".
            מיד אחרי ההגדרה היעדים יתעדכנו לפי הבדיקה האחרונה.
          </p>
          {onGoToInfo && (
            <button type="button" onClick={onGoToInfo} className="btn-blue mt-4 px-4 py-2 rounded-xl text-sm font-medium">
              מעבר לפרטי בית הספר
            </button>
          )}
        </div>
      ) : loading || logsLoading ? (
        <div role="status" aria-label="טוען יעדים" className="flex justify-center py-10">
          <div aria-hidden="true" className="spinner w-7 h-7" />
        </div>
      ) : (
        <>
          <div className="glass-card rounded-2xl overflow-hidden border border-slate-200">
            <table className="w-full text-right border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50/80">
                    <th scope="col" className="py-3 px-2 pr-3 text-xs font-semibold text-slate-500 whitespace-nowrap">תאריך יעד</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500 whitespace-nowrap">סוג</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500 whitespace-nowrap">יעד</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500 whitespace-nowrap">מצב נוכחי</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500 whitespace-nowrap">עמידה ביעד</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500 whitespace-nowrap">הערות</th>
                  </tr>
                </thead>
                <tbody>
                  {goals.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="py-12 text-center text-sm text-slate-400">
                        אין יעדים להצגה עבור חטיבה זו
                      </td>
                    </tr>
                  ) : goals.map(goal => {
                    const noClass = goal.met === false ? "bg-red-500 text-white" : "bg-white text-slate-400 hover:bg-slate-50";
                    const yesClass = goal.met === true ? "bg-green-500 text-white" : "bg-white text-slate-400 hover:bg-slate-50";
                    const currentStatus = goal.goal_type === "planning"
                      ? fmtPct(latestBudgetOverview?.pct_plan)
                      : fmtPct(latestBudgetOverview?.pct_tanuz);
                    const notes = Array.isArray(goal.notes) ? goal.notes : [];
                    const lastNote = notes[notes.length - 1];
                    const locked = goal.automation_active === false && lastNote?.source === "auto";
                    return (
                      <tr key={goal.key} className="border-b border-slate-100 hover:bg-slate-50/50 transition-colors">
                        <td className="py-2.5 px-2 pr-3 text-sm text-slate-700 tabular-nums whitespace-nowrap">{formatGoalDate(goal.target_date)}</td>
                        <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">{goal.goal_type === "planning" ? "תכנון" : "דיווח"}</td>
                        <td className="py-2.5 px-2 text-sm text-slate-700 tabular-nums">{goal.goal_number}</td>
                        <td className="py-2.5 px-2 text-sm text-slate-700 tabular-nums">{currentStatus}</td>
                        <td className="py-2.5 px-2">
                          <div
                            role="group"
                            aria-label={`עמידה ביעד: ${goal.goal_type === "planning" ? "תכנון" : "דיווח"} ${goal.goal_number}`}
                            className={`inline-flex rounded-lg border border-slate-200 overflow-hidden text-xs font-semibold flex-shrink-0 ${savingKey === goal.key ? "opacity-50 pointer-events-none" : ""}`}
                            style={{ direction: "ltr" }}
                          >
                            <button
                              type="button"
                              onClick={() => toggleMet(goal, false)}
                              aria-pressed={goal.met === false}
                              className={`px-3 py-1.5 transition-colors focus:outline-none ${noClass}`}
                            >לא</button>
                            <button
                              type="button"
                              onClick={() => toggleMet(goal, true)}
                              aria-pressed={goal.met === true}
                              className={`px-3 py-1.5 border-r border-slate-200 transition-colors focus:outline-none ${yesClass}`}
                            >כן</button>
                          </div>
                        </td>
                        <td className="py-2.5 px-2 text-xs text-slate-500 min-w-[220px] max-w-[340px]">
                          {notes.length === 0 ? (
                            <span className="text-slate-300">—</span>
                          ) : (
                            <div className="flex flex-col gap-1">
                              {locked && (
                                <span className="text-slate-400 inline-flex items-center gap-1" title="עבר תאריך היעד — עדכון ידני בלבד">
                                  <span aria-hidden="true">🔒</span>
                                </span>
                              )}
                              {notes.map((n, i) => (
                                <span key={i} className="leading-snug">{n.text}</span>
                              ))}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
          </div>

          <div className="mt-32">
            <h2 className="text-lg font-bold text-slate-900 mb-4">תאריכים חשובים</h2>
            <div className="glass-card rounded-2xl overflow-hidden border border-slate-200">
              <table className="w-full text-right border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50/80">
                    <th scope="col" className="py-3 px-2 pr-3 text-xs font-semibold text-slate-500 whitespace-nowrap">תאריך</th>
                    <th scope="col" className="py-3 px-2 text-xs font-semibold text-slate-500">מהות</th>
                  </tr>
                </thead>
                <tbody>
                  {importantDates.length === 0 ? (
                    <tr>
                      <td colSpan={2} className="py-12 text-center text-sm text-slate-400">
                        אין תאריכים חשובים להצגה עבור חטיבה זו
                      </td>
                    </tr>
                  ) : importantDates.map(d => (
                    <tr key={d.label} className="border-b border-slate-100 hover:bg-slate-50/50 transition-colors">
                      <td className="py-2.5 px-2 pr-3 text-sm text-slate-700 tabular-nums whitespace-nowrap">{formatGoalDate(d.target_date)}</td>
                      <td className="py-2.5 px-2 text-sm text-slate-700">{d.label}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </fieldset>
  );
}
