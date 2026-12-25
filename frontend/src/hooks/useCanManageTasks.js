import { useEffect, useState } from "react";
import axios from "axios";
import { supabase } from "../lib/supabase";

// May the current user create / send / edit school tasks, rounds and advisors' tasks?
// Owner/manager: yes. An advisor: only with "הרשאות ניהול" → משימות → "יצירה, שליחה ועריכה"
// (admin_access.py — the server enforces it on every write; this only hides what would be
// refused). Read from /users/me by each screen itself, so it also holds in the floating task
// window (TaskPanel), which lives outside ניהול → משימות. false until known: an action never
// shows for a moment and then disappears. If /users/me fails, the session's role decides — an
// owner/manager must never lose their actions to a passing network error (an advisor then
// stays view-only, which the server would enforce anyway).
export function useCanManageTasks() {
  const [canManage, setCanManage] = useState(false);
  useEffect(() => {
    let alive = true;
    axios.get("/schools/users/me").then(res => {
      if (!alive) return;
      const role = res.data?.role;
      setCanManage(role === "owner" || role === "manager"
        || (role === "advisor" && (res.data?.admin_actions || []).includes("admin_tasks_manage")));
    }).catch(() => {
      supabase.auth.getSession().then(({ data }) => {
        const role = data.session?.user?.user_metadata?.role;
        if (alive && (role === "owner" || role === "manager")) setCanManage(true);
      }).catch(() => {});
    });
    return () => { alive = false; };
  }, []);
  return canManage;
}
