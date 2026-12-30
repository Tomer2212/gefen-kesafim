import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import DirectStyleDateInput from "../tasks/DirectStyleDateInput";
import { SchoolMultiPickerModal } from "../meetings/SchoolPickerCell";
import { URGENCY_LABELS } from "./personTaskColumns";
import { metricDescription, STAGE_LABELS } from "./PersonTaskDetailContent";
import PersonTaskUserPicker, { assignableUsersFor } from "./PersonTaskUserPicker";

const PROBLEM_TEXT = {
  no_service_type: 'לא הוגדר "סוג שירות" לבית הספר — יש להגדיר בכרטיס בית הספר ואז ללחוץ "בדוק שוב".',
  missing: 'לא הוגדר יועץ מלווה לבית הספר בתחום הזה — יש להגדיר בכרטיס בית הספר ואז ללחוץ "בדוק שוב".',
};

const schoolText = s => [s.school_name, s.authority, s.symbol].filter(Boolean).join(" - ") || "בית ספר";

function workBadges(t, metricKind) {
  const mv = t.metric_value || {};
  const out = [];
  if (t.completed && metricKind !== "field") out.push("✓ השלים");
  if (mv.file_key) out.push("📎 העלה קובץ");
  if (mv.value != null) out.push("מילא מספר");
  if ((t.notes || "").trim()) out.push("יש הערה");
  return out;
}

// Asked before saving an edit that removes someone who already worked on the task (409
// removes_progress from PATCH /person-tasks/{id}). Portaled, and its keys stop here, so Esc
// closes only this window — never the edit window under it.
function RemoveProgressDialog({ items, saving, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return createPortal(
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm p-4" style={{ zIndex: 80 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="pte-remove-title" aria-describedby="pte-remove-desc"
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        className="bg-white rounded-2xl shadow-2xl p-6 w-[460px] max-w-full flex flex-col gap-3">
        <h2 id="pte-remove-title" className="text-base font-bold text-slate-800">להסיר מהמשימה גם מי שכבר עבד עליה?</h2>
        <div id="pte-remove-desc" className="text-sm text-slate-600 space-y-2">
          <p>ההסרה תמחק את מה שהם כבר עשו במשימה. לא ניתן לשחזר את זה.</p>
          <ul className="space-y-1 max-h-48 overflow-y-auto">
            {items.map(i => {
              const done = [i.completed && "סימן/ה שהשלים", i.has_value && "מילא/ה מספר", i.has_file && "העלה/תה קובץ", i.has_note && "יש הערה"].filter(Boolean);
              return (
                <li key={i.target_id} className="bg-amber-50 border border-amber-200 rounded-lg px-3 py-1.5">
                  <b className="text-slate-800">{(i.names || []).join(", ") || "—"}</b>
                  {i.school_name && <> · {i.school_name}{i.target_division_type && STAGE_LABELS[i.target_division_type] ? ` (${STAGE_LABELS[i.target_division_type]})` : ""}</>}
                  <span className="block text-xs text-slate-600">{done.join(", ")}</span>
                </li>
              );
            })}
          </ul>
        </div>
        <div className="flex gap-3 justify-end mt-1">
          <button type="button" onClick={onCancel} disabled={saving}
            className="px-5 py-2 rounded-xl border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold">
            ביטול
          </button>
          <button type="button" onClick={onConfirm} disabled={saving}
            className="px-5 py-2 rounded-xl bg-red-600 hover:bg-red-700 text-white text-sm font-semibold disabled:opacity-60">
            {saving ? "שומר..." : "הסר בכל זאת ושמור"}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

// "ערוך משימה" (creator only) — the details, plus who the task is on: the user list of a
// "משתמשים ספציפיים" task, or the schools (and their advisors) of a "יועץ מלווה" task. The
// success metric and the academic year stay as created. Everything is a draft until "שמור
// שינויים" — one PATCH; whoever is added or removed gets a notification (see patch_person_task).
export default function PersonTaskEditModal({ task, onClose, onSaved }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [name, setName] = useState(task.name || "");
  const [description, setDescription] = useState(task.description || "");
  const [dueDate, setDueDate] = useState(task.due_date || "");
  const [urgency, setUrgency] = useState(task.urgency ?? 1);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const nameSet = name.trim().length > 0;
  const descriptionSet = description.trim().length > 0;

  const isUsers = task.assignment_mode === "users";
  const isScheduled = task.status === "scheduled";
  const [full, setFull] = useState(null); // GET /person-tasks/{id} (with targets)
  const [loadError, setLoadError] = useState(false);
  const [fieldMeta, setFieldMeta] = useState(null);
  const [orgUsers, setOrgUsers] = useState([]);
  const [currentUserRole, setCurrentUserRole] = useState(null);

  // users mode
  const [selectedUserIds, setSelectedUserIds] = useState(null);
  // schools mode: {school_id: [advisor ids that stay]} + schools being added
  const [kept, setKept] = useState(null);
  const [addedIds, setAddedIds] = useState([]);
  const [addRows, setAddRows] = useState([]); // rows of POST /{id}/schools/check for addedIds
  const [checking, setChecking] = useState(false);
  const [resolved, setResolved] = useState({}); // "school_id:division" -> [advisor ids]
  const [showPicker, setShowPicker] = useState(false);
  const [pickerIds, setPickerIds] = useState([]);
  const [progressItems, setProgressItems] = useState(null);

  useEffect(() => {
    axios.get(`/person-tasks/${task.id}`)
      .then(r => setFull(r.data))
      .catch(() => setLoadError(true));
    axios.get("/tasks/field-options").then(r => setFieldMeta({
      fieldOptions: r.data?.fields || [], goalOptions: r.data?.goal_options || [],
      divisionOptions: r.data?.division_options || [], controlLetterFields: r.data?.control_letter_fields || [],
    })).catch(() => {});
    if (isUsers) {
      axios.get("/schools/users/all").then(r => setOrgUsers(r.data || [])).catch(() => {});
      axios.get("/schools/users/me").then(r => setCurrentUserRole(r.data?.role)).catch(() => {});
    }
  }, [task.id, isUsers]);

  const metricKind = (full?.success_metric || task.success_metric || {}).kind;
  const targets = useMemo(() => full?.targets || [], [full]);

  // ---- users mode --------------------------------------------------------------------------
  const originalUserIds = useMemo(() => {
    if (!full) return [];
    if (isScheduled) return full.target_user_ids || [];
    return [...new Set(targets.flatMap(t => t.assignee_ids || []))];
  }, [full, targets, isScheduled]);
  useEffect(() => {
    if (full && isUsers && selectedUserIds === null) setSelectedUserIds(originalUserIds);
  }, [full, isUsers, originalUserIds, selectedUserIds]);

  const assignableUsers = assignableUsersFor(orgUsers, currentUserRole);
  const userBadges = useMemo(() => {
    const out = {};
    for (const t of targets) for (const aid of t.assignee_ids || []) {
      const b = workBadges(t, metricKind);
      if (b.length) out[aid] = [...new Set([...(out[aid] || []), ...b])];
    }
    return out;
  }, [targets, metricKind]);
  const extraUsers = useMemo(() => {
    const assignable = new Set(assignableUsers.map(u => u.id));
    const byId = new Map(orgUsers.map(u => [u.id, u]));
    const namesById = {};
    for (const t of targets) (t.assignee_ids || []).forEach((aid, i) => { namesById[aid] = (t.assignee_names || [])[i]; });
    return originalUserIds.filter(id => !assignable.has(id)).map(id => {
      const u = byId.get(id);
      if (u) return u;
      const nm = namesById[id];
      return { id, full_name: nm && nm !== id ? `${nm} (לא בארגון)` : "משתמש שאינו בארגון" };
    });
  }, [assignableUsers, orgUsers, targets, originalUserIds]);

  const usersAdded = (selectedUserIds || []).filter(id => !originalUserIds.includes(id));
  const usersRemoved = originalUserIds.filter(id => !(selectedUserIds || []).includes(id));
  const usersChanged = isUsers && selectedUserIds !== null && (usersAdded.length > 0 || usersRemoved.length > 0);

  // ---- schools mode ------------------------------------------------------------------------
  const schoolGroups = useMemo(() => {
    const map = new Map();
    for (const t of targets) {
      if (!t.school_id) continue;
      if (!map.has(t.school_id)) map.set(t.school_id, { school_id: t.school_id, label: schoolText(t), advisors: new Map(), targets: [] });
      const g = map.get(t.school_id);
      g.targets.push(t);
      (t.assignee_ids || []).forEach((aid, i) => g.advisors.set(aid, (t.assignee_names || [])[i] || aid));
    }
    return [...map.values()].sort((a, b) => a.label.localeCompare(b.label, "he"));
  }, [targets]);
  useEffect(() => {
    if (full && !isUsers && kept === null) {
      setKept(Object.fromEntries(schoolGroups.map(g => [g.school_id, [...g.advisors.keys()]])));
    }
  }, [full, isUsers, kept, schoolGroups]);

  const removedSchools = kept ? schoolGroups.filter(g => !(kept[g.school_id] || []).length) : [];
  const advisorRemovals = kept ? schoolGroups.reduce((n, g) => n + ((kept[g.school_id] || []).length ? g.advisors.size - kept[g.school_id].length : 0), 0) : 0;
  const schoolsChanged = !isUsers && kept !== null && (removedSchools.length > 0 || advisorRemovals > 0 || addedIds.length > 0);

  function toggleAdvisor(schoolId, advisorId) {
    setKept(prev => {
      const cur = prev[schoolId] || [];
      return { ...prev, [schoolId]: cur.includes(advisorId) ? cur.filter(x => x !== advisorId) : [...cur, advisorId] };
    });
  }
  function setSchoolRemoved(group, removed) {
    setKept(prev => ({ ...prev, [group.school_id]: removed ? [] : [...group.advisors.keys()] }));
  }

  async function checkAdded(ids) {
    if (!ids.length) { setAddRows([]); return; }
    setChecking(true);
    try {
      const r = await axios.post(`/person-tasks/${task.id}/schools/check`, { school_ids: ids });
      setAddRows(r.data?.rows || []);
    } catch {
      setError("בדיקת בתי הספר שנוספו נכשלה — נסה שוב.");
    } finally {
      setChecking(false);
    }
  }
  function closePicker() {
    setShowPicker(false);
    const existing = new Set(schoolGroups.map(g => g.school_id));
    const ids = pickerIds.filter(id => !existing.has(id));
    setAddedIds(ids);
    setResolved(prev => Object.fromEntries(Object.entries(prev).filter(([k]) => ids.includes(k.split(":")[0]))));
    checkAdded(ids);
  }
  function removeAdded(schoolId) {
    const ids = addedIds.filter(id => id !== schoolId);
    setAddedIds(ids);
    setPickerIds(ids);
    setAddRows(prev => prev.filter(r => r.school_id !== schoolId));
  }
  function toggleCandidate(row, candidateId) {
    const key = `${row.school_id}:${row.division}`;
    setResolved(prev => {
      const cur = new Set(prev[key] || []);
      cur.has(candidateId) ? cur.delete(candidateId) : cur.add(candidateId);
      return { ...prev, [key]: [...cur] };
    });
  }
  const addedBySchool = useMemo(() => {
    const map = new Map();
    for (const r of addRows) {
      if (!map.has(r.school_id)) map.set(r.school_id, { school_id: r.school_id, label: schoolText(r), rows: [] });
      map.get(r.school_id).rows.push(r);
    }
    return [...map.values()];
  }, [addRows]);
  const unresolvedAdds = addRows.filter(r => r.kind !== "ok" && !(r.kind === "multiple" && (resolved[`${r.school_id}:${r.division}`] || []).length));

  // ---- save --------------------------------------------------------------------------------
  const peopleReady = isUsers
    ? (selectedUserIds === null || selectedUserIds.length > 0)
    : (!checking && unresolvedAdds.length === 0 && (kept === null || schoolGroups.length - removedSchools.length + addedBySchool.length > 0));
  const canSave = nameSet && descriptionSet && peopleReady && !saving && (!!full || loadError);

  async function handleSave(confirmRemove = false) {
    setSaving(true);
    setError(null);
    const body = {
      name: name.trim(), description: description.trim(),
      due_date: dueDate || undefined, urgency,
    };
    if (usersChanged) body.user_ids = selectedUserIds;
    if (schoolsChanged) {
      body.schools = kept;
      if (addedIds.length) {
        body.add_school_ids = addedIds;
        body.resolved_school_assignees = resolved;
      }
    }
    if (confirmRemove) {
      // Exactly what the warning showed — anything done since is asked about again.
      body.confirm_remove_progress = true;
      body.confirmed_target_ids = (progressItems || []).map(i => i.target_id);
    }
    try {
      const res = await axios.patch(`/person-tasks/${task.id}`, body);
      setProgressItems(null);
      onSaved(res.data);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 409 && detail?.code === "removes_progress") {
        setProgressItems(detail.items || []);
      } else if (err?.response?.status === 409 && detail?.code === "routing_problems") {
        setProgressItems(null);
        setAddRows(detail.rows || []);
        setError("יש בתי ספר שנוספו ועדיין לא ברור למי לשלוח להם את המשימה — ראו למטה.");
      } else {
        setProgressItems(null);
        setError((typeof detail === "string" ? detail : detail?.message) || "עדכון המשימה נכשל — נסה שוב.");
      }
    } finally {
      setSaving(false);
    }
  }

  const summary = isUsers
    ? [usersAdded.length && `יתווספו ${usersAdded.length}`, usersRemoved.length && `יוסרו ${usersRemoved.length}`].filter(Boolean).join(" · ")
    : [addedBySchool.length && `בתי ספר שיתווספו: ${addedBySchool.length}`, removedSchools.length && `בתי ספר שיוסרו: ${removedSchools.length}`, advisorRemovals && `יועצים שיוסרו מבית ספר: ${advisorRemovals}`].filter(Boolean).join(" · ");

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="person-task-edit-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl max-h-[88vh] flex flex-col"
      >
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="person-task-edit-title" className="font-bold text-slate-800">עריכת משימה</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>

        <div className="px-6 py-4 space-y-4 text-sm overflow-y-auto flex-1">
          <div>
            <label htmlFor="pte-name" className="block text-xs font-semibold text-slate-600 mb-1">שם המשימה</label>
            <input id="pte-name" value={name} onChange={e => setName(e.target.value)} className="w-full border border-slate-200 rounded-lg px-3 py-2" />
            {!nameSet && <p role="alert" className="text-xs text-red-600 mt-1">יש למלא שם למשימה — שדה חובה.</p>}
          </div>
          <div>
            <label htmlFor="pte-desc" className="block text-xs font-semibold text-slate-600 mb-1">מה צריך לעשות? (ההסבר יוצג למשתמשים שעליהם מוטלת המשימה, מומלץ לכלול מהו המדד להשלמת המשימה)</label>
            <textarea id="pte-desc" rows={3} value={description} onChange={e => setDescription(e.target.value)} className="w-full border border-slate-200 rounded-lg px-3 py-2" />
            {!descriptionSet && <p role="alert" className="text-xs text-red-600 mt-1">יש למלא הסבר למשימה — שדה חובה.</p>}
          </div>
          <div className="flex items-center gap-4">
            <div>
              <label htmlFor="pte-due" className="block text-xs font-semibold text-slate-600 mb-1">תאריך יעד (אופציונלי)</label>
              <DirectStyleDateInput id="pte-due" value={dueDate} onChange={setDueDate} />
            </div>
            <div>
              <label htmlFor="pte-urgency" className="block text-xs font-semibold text-slate-600 mb-1">רמת דחיפות</label>
              <select id="pte-urgency" value={urgency} onChange={e => setUrgency(Number(e.target.value))} className="border border-slate-200 rounded-lg px-3 py-2 bg-white">
                {Object.entries(URGENCY_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </div>
          </div>

          <div className="bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
            <div className="text-xs font-semibold text-slate-600">מדד הצלחה</div>
            <div className="text-slate-800">{metricDescription(full?.success_metric || task.success_metric || {}, fieldMeta)}</div>
            <div className="text-xs text-slate-500 mt-0.5">לא ניתן לשנות את מדד ההצלחה אחרי שהמשימה נוצרה.</div>
          </div>

          <div className="border-t border-slate-100 pt-3 space-y-2">
            <p className="text-sm font-semibold text-slate-800">על מי מוטלת המשימה?</p>
            {loadError ? (
              <p role="alert" className="text-xs text-red-600">טעינת רשימת המשתמשים נכשלה — אפשר לשמור את שאר הפרטים, או לסגור ולנסות שוב.</p>
            ) : !full ? (
              <div role="status" aria-label="טוען את רשימת המשתמשים" className="flex justify-center py-4"><div aria-hidden="true" className="spinner w-6 h-6" /></div>
            ) : isUsers ? (
              <>
                {isScheduled && <p className="text-xs text-slate-500">המשימה מתוזמנת — היא תישלח לרשימה הזו בזמן ההפעלה.</p>}
                <PersonTaskUserPicker
                  users={assignableUsers}
                  selectedIds={selectedUserIds || []}
                  onChange={setSelectedUserIds}
                  extraUsers={extraUsers}
                  badges={userBadges}
                  idPrefix="pte"
                />
                {selectedUserIds?.length === 0 && <p role="alert" className="text-xs text-red-600">יש להשאיר לפחות משתמש אחד במשימה.</p>}
              </>
            ) : isScheduled ? (
              <p className="text-xs text-slate-600">המשימה מתוזמנת — בתי הספר והיועצים ייקבעו לפי הסינון בזמן ההפעלה, ולכן אין עדיין מה לערוך כאן.</p>
            ) : (
              <>
                <div className="border border-slate-200 rounded-xl max-h-72 overflow-y-auto">
                  <table className="w-full text-xs">
                    <thead className="sticky top-0 bg-slate-50">
                      <tr>
                        <th scope="col" className="text-right px-2.5 py-1.5 font-semibold text-slate-600">בית ספר</th>
                        <th scope="col" className="text-right px-2.5 py-1.5 font-semibold text-slate-600">יועץ מלווה</th>
                        <th scope="col" className="text-right px-2.5 py-1.5 font-semibold text-slate-600">מצב</th>
                        <th scope="col" className="px-2.5 py-1.5"><span className="sr-only">פעולה</span></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {schoolGroups.map(g => {
                        const keep = kept?.[g.school_id] || [];
                        const removed = keep.length === 0;
                        return (
                          <tr key={g.school_id} className={removed ? "bg-red-50/60 text-slate-400" : ""}>
                            <td className={`px-2.5 py-1.5 ${removed ? "line-through" : "text-slate-800"}`}>{g.label}</td>
                            <td className="px-2.5 py-1.5">
                              <div className="flex flex-wrap gap-1">
                                {[...g.advisors.entries()].map(([aid, aname]) => {
                                  const on = keep.includes(aid);
                                  return (
                                    <span key={aid} className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 border ${on ? "bg-blue-50 border-blue-200 text-blue-800" : "bg-white border-slate-200 text-slate-400 line-through"}`}>
                                      {aname}
                                      {!removed && g.advisors.size > 1 && (
                                        <button type="button" onClick={() => toggleAdvisor(g.school_id, aid)}
                                          aria-label={on ? `הסר את ${aname} מבית הספר הזה` : `החזר את ${aname}`}
                                          className="text-[11px] leading-none hover:text-red-600">
                                          {on ? "✕" : "↺"}
                                        </button>
                                      )}
                                    </span>
                                  );
                                })}
                              </div>
                            </td>
                            <td className="px-2.5 py-1.5 whitespace-nowrap">
                              {g.targets.map(t => (
                                <span key={t.id} className="block">
                                  {t.completed ? <span className="text-emerald-600">✓ הושלם</span> : <span className="text-slate-500">טרם הושלם</span>}
                                  {g.targets.length > 1 && STAGE_LABELS[t.target_division_type] ? ` (${STAGE_LABELS[t.target_division_type]})` : ""}
                                </span>
                              ))}
                            </td>
                            <td className="px-2.5 py-1.5 text-left">
                              <button type="button" onClick={() => setSchoolRemoved(g, !removed)}
                                className={`px-2 py-1 rounded-lg font-medium ${removed ? "bg-slate-100 text-slate-700 hover:bg-slate-200" : "text-red-600 hover:bg-red-50"}`}>
                                {removed ? "החזר" : "הסר"}
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                      {addedBySchool.map(g => {
                        const problems = g.rows.filter(r => r.kind !== "ok");
                        return (
                          <tr key={`add-${g.school_id}`} className="bg-emerald-50/60">
                            <td className="px-2.5 py-1.5 text-slate-800">
                              {g.label} <span className="text-[11px] text-emerald-700 font-semibold">(יתווסף)</span>
                            </td>
                            <td className="px-2.5 py-1.5" colSpan={2}>
                              {g.rows.map(r => (
                                <div key={`${r.division || "none"}`}>
                                  {r.kind === "ok" && <span className="text-slate-700">{r.advisor_name}{r.division_label ? ` [${r.division_label}]` : ""}</span>}
                                  {PROBLEM_TEXT[r.kind] && <span className="text-amber-700">{PROBLEM_TEXT[r.kind]}</span>}
                                  {r.kind === "multiple" && (
                                    <div className="space-y-0.5">
                                      <span className="text-amber-700">יש כמה יועצים מלווים{r.division_label ? ` [${r.division_label}]` : ""} — בחר/י אחד או יותר:</span>
                                      {r.candidates.map(c => (
                                        <label key={c.id} className="flex items-center gap-1.5">
                                          <input type="checkbox" checked={(resolved[`${r.school_id}:${r.division}`] || []).includes(c.id)} onChange={() => toggleCandidate(r, c.id)} />
                                          {c.name}
                                        </label>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              ))}
                              {problems.some(r => PROBLEM_TEXT[r.kind]) && (
                                <button type="button" onClick={() => checkAdded(addedIds)} disabled={checking}
                                  className="mt-1 px-2 py-0.5 rounded-lg bg-slate-100 text-slate-700 hover:bg-slate-200 disabled:opacity-60">
                                  {checking ? "בודק..." : "בדוק שוב"}
                                </button>
                              )}
                            </td>
                            <td className="px-2.5 py-1.5 text-left">
                              <button type="button" onClick={() => removeAdded(g.school_id)} className="px-2 py-1 rounded-lg font-medium text-red-600 hover:bg-red-50">
                                בטל
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="flex items-center gap-3">
                  <button type="button" onClick={() => { setPickerIds(addedIds); setShowPicker(true); }}
                    className="text-xs px-3 py-1.5 rounded-lg font-medium bg-slate-100 text-slate-700 hover:bg-slate-200">
                    + הוסף בתי ספר
                  </button>
                  {checking && <span role="status" className="text-xs text-slate-500">בודק למי לשלוח...</span>}
                </div>
                <p className="text-xs text-slate-500">בבית ספר חדש, המשימה תישלח ליועץ המלווה שלו בכרטיס בית הספר.</p>
              </>
            )}
          </div>

          {summary && (
            <p className="text-xs font-semibold text-slate-700 bg-blue-50 border border-blue-100 rounded-lg px-3 py-2">
              {summary} — מי שנוסף או הוסר יקבל על כך התראה.
            </p>
          )}
          <p className="text-xs text-slate-500">שינויים בפרטי המשימה ישלחו התראה מיידית לכל מי שהמשימה מוטלת עליו, עם פירוט מה השתנה.</p>
          {error && <p role="alert" className="text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}
        </div>

        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
          <button type="button" onClick={() => handleSave(false)} disabled={!canSave} className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40">
            {saving ? "שומר..." : "שמור שינויים"}
          </button>
        </div>
      </div>

      {showPicker && (
        // Its keys stop here — Esc closes the picker, never the edit window behind it.
        <div onKeyDown={e => e.stopPropagation()}>
          <SchoolMultiPickerModal selectedIds={pickerIds} onChange={setPickerIds} onClose={closePicker} scopeAdmin
            excludeIds={schoolGroups.map(g => g.school_id)} />
        </div>
      )}
      {progressItems && (
        <RemoveProgressDialog
          items={progressItems}
          saving={saving}
          onCancel={() => setProgressItems(null)}
          onConfirm={() => handleSave(true)}
        />
      )}
    </div>
  );
}
