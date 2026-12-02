import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import axios from "axios";

const SURFACE = { headers: { "X-Client-Surface": "advisor_pending_alert" } };
const TYPE_LABELS = { gefen: "גפן", current: "שוטף", district: "מחוז" };
const SERVICE_TYPE_LABELS = { gefen: "גפן", current: "שוטף", gefen_current: "גפן+שוטף", district: "מחוז", takuma: "תקומה" };

// The live list behind the daily "יועץ מלווה טרם הוגדר" alert (owners/managers): every active
// client school with a required accompanying advisor type that has no advisor — marked "טרם הוגדר"
// or simply missing. An advisor can be set right here; a school leaves the list once it has all.
// GET /schools/advisor-pending → advisor_pending_alerts.schools_without_advisor.
export default function AdvisorPendingPanel({ onEmpty }) {
  const [rows, setRows] = useState(null);
  const [users, setUsers] = useState([]);
  const [error, setError] = useState("");
  const [drafts, setDrafts] = useState({});
  const [savingKey, setSavingKey] = useState(null);
  const [saveError, setSaveError] = useState("");

  function load() {
    setError("");
    axios.get("/schools/advisor-pending")
      .then(res => {
        const list = res.data?.schools || [];
        setRows(list);
        if (list.length === 0 && onEmpty) onEmpty();
      })
      .catch(() => setError("טעינת הרשימה נכשלה"));
  }

  useEffect(() => {
    load();
    axios.get("/schools/users/all").then(res => setUsers(res.data || [])).catch(() => setUsers([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function save(row, type) {
    const key = `${row.school_id}:${type}`;
    const advisorId = drafts[key];
    if (!advisorId) return;
    setSavingKey(key);
    setSaveError("");
    try {
      await axios.post(`/schools/${row.school_id}/advisors/${type}`, { advisor_id: advisorId }, SURFACE);
      const next = rows
        .map(r => (r.school_id !== row.school_id ? r : {
          ...r, pending: r.pending.filter(t => t !== type), missing: r.missing.filter(t => t !== type),
        }))
        .filter(r => r.pending.length || r.missing.length);
      setRows(next);
      if (next.length === 0 && onEmpty) onEmpty();
    } catch {
      setSaveError(`שמירת היועץ עבור ${row.school_name} נכשלה — נסו שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  if (error) {
    return (
      <div role="alert" className="text-sm text-red-700 bg-red-50 rounded-lg px-3 py-2 flex items-center gap-2">
        {error}
        <button type="button" onClick={load} className="underline">נסו שוב</button>
      </div>
    );
  }
  if (rows === null) {
    return <p role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</p>;
  }
  if (rows.length === 0) {
    return <p className="text-sm text-emerald-700">לכל בתי הספר הוגדר יועץ מלווה.</p>;
  }

  return (
    <div className="flex flex-col gap-2">
      {saveError && <p role="alert" className="text-sm text-red-700 bg-red-50 rounded-lg px-3 py-2">{saveError}</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm" dir="rtl">
          <thead>
            <tr className="text-xs text-slate-500 border-b border-slate-200">
              <th scope="col" className="text-right px-2 py-2 font-semibold">בית ספר</th>
              <th scope="col" className="text-right px-2 py-2 font-semibold">סוג שירות</th>
              <th scope="col" className="text-right px-2 py-2 font-semibold">יועץ מלווה חסר</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(row => (
              <tr key={row.school_id} className="border-b border-slate-100 align-top">
                <td className="px-2 py-2">
                  <Link to={`/school/${row.school_id}`} className="font-medium text-blue-700 hover:underline">{row.school_name}</Link>
                  <span className="block text-xs text-slate-500">
                    {[row.symbol && `סמל ${row.symbol}`, row.city].filter(Boolean).join(" · ")}
                  </span>
                </td>
                <td className="px-2 py-2 whitespace-nowrap">{SERVICE_TYPE_LABELS[row.service_type] || row.service_type || "—"}</td>
                <td className="px-2 py-2">
                  <div className="flex flex-col gap-1.5">
                    {[...row.pending, ...row.missing].map(type => {
                      const key = `${row.school_id}:${type}`;
                      const marked = row.pending.includes(type);
                      return (
                        <div key={type} className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-xs font-medium text-slate-700 w-12">{TYPE_LABELS[type]}</span>
                          <span className={`text-[11px] px-1.5 py-0.5 rounded-md border ${marked
                            ? "bg-orange-50 text-orange-800 border-orange-200" : "bg-red-50 text-red-700 border-red-200"}`}>
                            {marked ? "טרם הוגדר" : "חסר (לא סומן)"}
                          </span>
                          <label htmlFor={`pending-${key}`} className="sr-only">יועץ מלווה {TYPE_LABELS[type]} — {row.school_name}</label>
                          <select id={`pending-${key}`} value={drafts[key] || ""}
                            onChange={e => setDrafts(d => ({ ...d, [key]: e.target.value }))}
                            className="text-xs border border-slate-300 rounded-lg px-2 py-1 bg-white min-w-[9rem]">
                            <option value="" disabled>בחר יועץ...</option>
                            {users.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                          </select>
                          <button type="button" onClick={() => save(row, type)} disabled={!drafts[key] || savingKey === key}
                            className="text-xs px-2.5 py-1 rounded-lg font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                            {savingKey === key ? "שומר..." : "שמור"}
                          </button>
                        </div>
                      );
                    })}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
