import { useState } from "react";

const ROLE_LABELS = { owner: "בעלים", manager: "מנהל", advisor: "יועץ" };

// Who may be given a person-task, by the caller's role — owner: anyone; manager (or an advisor
// with "הרשאות ניהול" → משימות → יצירה ושליחה, who assigns like a manager): managers + advisors.
// The server enforces the same rule (person_tasks_router._can_assign_task_to).
export function assignableUsersFor(orgUsers, currentUserRole) {
  return orgUsers.filter(u => {
    if (currentUserRole === "owner") return true;
    if (currentUserRole === "manager" || currentUserRole === "advisor") return u.role === "manager" || u.role === "advisor";
    return false;
  });
}

// The "משתמשים ספציפיים" list — shared by the create wizard and "ערוך משימה".
// `users`: who can be ticked. `extraUsers`: people already on the task who aren't in `users`
// (left the org, or a role the editor can't assign) — shown so they can be removed, never
// ticked back in. `badges`: {user_id: [short labels]} next to a name (e.g. "✓ השלים").
export default function PersonTaskUserPicker({ users, selectedIds, onChange, extraUsers = [], badges = {}, idPrefix = "pt" }) {
  const [search, setSearch] = useState("");
  const q = search.trim().toLowerCase();
  const matches = u => !q || (u.full_name || "").toLowerCase().includes(q) || (u.email || "").toLowerCase().includes(q);
  const filtered = users.filter(matches);
  const filteredExtra = extraUsers.filter(matches);

  function toggle(id) {
    onChange(selectedIds.includes(id) ? selectedIds.filter(x => x !== id) : [...selectedIds, id]);
  }
  function toggleGroup(groupUsers, groupSelected) {
    const groupIds = groupUsers.map(u => u.id);
    onChange(groupSelected
      ? selectedIds.filter(id => !groupIds.includes(id))
      : [...new Set([...selectedIds, ...groupIds])]);
  }

  const allSelected = users.length > 0 && users.every(u => selectedIds.includes(u.id));
  const advisorAccounts = users.filter(u => u.role === "advisor");
  const managerAccounts = users.filter(u => u.role === "manager");
  const allAdvisorsSelected = advisorAccounts.length > 0 && advisorAccounts.every(u => selectedIds.includes(u.id));
  const allManagersSelected = managerAccounts.length > 0 && managerAccounts.every(u => selectedIds.includes(u.id));

  const row = (u, { disabledTick = false } = {}) => (
    <label key={u.id} className={`flex items-center gap-2 px-3 py-2 hover:bg-slate-50 ${disabledTick ? "" : "cursor-pointer"}`}>
      <input
        type="checkbox"
        checked={selectedIds.includes(u.id)}
        disabled={disabledTick && !selectedIds.includes(u.id)}
        onChange={() => toggle(u.id)}
      />
      <span className="text-slate-800">{u.full_name || u.email || "משתמש"}</span>
      {u.role && <span className="text-xs text-slate-400">{ROLE_LABELS[u.role] || ""}</span>}
      {(badges[u.id] || []).map(b => (
        <span key={b} className="text-[11px] px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">{b}</span>
      ))}
    </label>
  );

  return (
    <div className="space-y-2">
      <label htmlFor={`${idPrefix}-user-search`} className="sr-only">חיפוש משתמש</label>
      <input
        id={`${idPrefix}-user-search`}
        type="search"
        value={search}
        onChange={e => setSearch(e.target.value)}
        placeholder="חיפוש לפי שם או אימייל..."
        className="w-full text-sm border border-slate-200 rounded-lg px-3 py-2 outline-none focus:border-blue-400"
      />
      <div className="border border-slate-200 rounded-xl max-h-56 overflow-y-auto divide-y divide-slate-100 bg-white">
        {users.length > 0 && (
          <label className="flex items-center gap-2 px-3 py-2 hover:bg-slate-50 cursor-pointer">
            <input type="checkbox" checked={allSelected} onChange={() => toggleGroup(users, allSelected)} />
            <span className="text-slate-800">כולם</span>
          </label>
        )}
        {advisorAccounts.length > 0 && (
          <label className="flex items-center gap-2 px-3 py-2 hover:bg-slate-50 cursor-pointer">
            <input type="checkbox" checked={allAdvisorsSelected} onChange={() => toggleGroup(advisorAccounts, allAdvisorsSelected)} />
            <span className="text-slate-800">כל חשבונות היועצים</span>
          </label>
        )}
        {managerAccounts.length > 0 && (
          <label className="flex items-center gap-2 px-3 py-2 hover:bg-slate-50 cursor-pointer">
            <input type="checkbox" checked={allManagersSelected} onChange={() => toggleGroup(managerAccounts, allManagersSelected)} />
            <span className="text-slate-800">כל חשבונות המנהלים</span>
          </label>
        )}
        {filtered.map(u => row(u))}
        {filteredExtra.map(u => row(u, { disabledTick: true }))}
        {filtered.length === 0 && filteredExtra.length === 0 && <p className="text-xs text-slate-400 px-3 py-3">לא נמצאו משתמשים</p>}
      </div>
    </div>
  );
}
