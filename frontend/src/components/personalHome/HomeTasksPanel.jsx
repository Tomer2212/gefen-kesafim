import { useEffect, useState } from "react";
import axios from "axios";
import PersonTasksTable from "../personTasks/PersonTasksTable";

// אזור אישי → ראשי → "משימות": the user's active person tasks, in the same table as the "משימות" tab
// (fewer columns — the panel is a quarter of the screen).
const HOME_COLUMNS = { name: true, urgency: true, due_date: true, days_to_deadline: true, cached_completed: true };

export default function HomeTasksPanel({ onCount }) {
  const [tasks, setTasks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  function load() {
    axios.get("/person-tasks/mine")
      .then(r => {
        const active = (Array.isArray(r.data) ? r.data : []).filter(t => t.status !== "archived");
        setTasks(active);
        setError("");
        onCount?.(active.length);
      })
      .catch(() => setError("שגיאה בטעינת המשימות"))
      .finally(() => setLoading(false));
  }
  useEffect(load, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (loading) return <div role="status" aria-label="טוען משימות" className="text-sm text-slate-400">טוען...</div>;
  if (error) return <p role="alert" className="text-sm text-red-600">{error}</p>;
  if (!tasks.length) return <p className="text-sm text-slate-400 text-center py-6">אין משימות פעילות 🎉</p>;
  return (
    <PersonTasksTable tasks={tasks} onChanged={load}
      onTaskRefreshed={fresh => setTasks(prev => prev.map(t => (t.id === fresh.id ? { ...t, ...fresh } : t)))}
      colVisible={HOME_COLUMNS} onlyCurrentUser />
  );
}
