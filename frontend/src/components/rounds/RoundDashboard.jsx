import { Fragment, useEffect, useMemo, useState } from "react";
import axios from "axios";
import * as XLSX from "xlsx";
import { usePolling } from "../../hooks/usePolling";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { useCanManageTasks } from "../../hooks/useCanManageTasks";
import { useTasks } from "../../context/TasksContext";
import TaskCreateWizard from "../tasks/TaskCreateWizard";
import RoundFieldDays from "./RoundFieldDays";
import RoundSetupScreen from "./RoundSetupScreen";
import RoundCapacitySection from "./RoundCapacitySection";
import RoundQuadrants, { QuadrantTile, useQuadrantLayout } from "./RoundQuadrants";
import RoundConflictsModal, { EXCEPTION_KIND_LABELS, useRoundSave } from "./RoundConflictsModal";
import { RoundMembershipList, membershipReasons } from "./RoundMembershipAlerts";
import PartExclusionsModal, { partExclusionsSavedNotice } from "./PartExclusionsModal";
import { MEETING_SERVICE_TYPE_LABELS, formatDateDMY } from "../tasks/taskShared";
import { exclusionTypesLabel } from "../tasks/AdvisorExclusionsEditor";
import TaskCoordinatorChoiceModal from "../tasks/TaskCoordinatorChoiceModal";
import {
  ROUND_STATUS_META, ROUND_STATUS_ORDER, ROUND_PROBLEM_LABELS, STALE_REQUEST_DAYS, requirementLabel, daysSince,
  PLAN_PART_LABELS,
  MEETING_KIND_ORDER, meetingKindOf, meetingKindLabel,
  marksPerMeeting,
  MONTH_NAMES,
} from "./roundsShared";

// One "סבב פגישות": where every school stands, what to do next, and the round's tasks.
// Data: GET /rounds/{id} (backend/meeting_rounds.compute_round). Tasks are created through the
// regular TaskCreateWizard, pre-filled for the chosen schools (roundContext).
const WAITING = new Set(["requested", "opened"]);

// Why a physical-task button is disabled, right under it, with a way to fix it.
function FieldDaysMissingNote({ id, names, onGo }) {
  return (
    <p id={id} className="text-xs text-amber-800 bg-amber-100/70 rounded-lg px-2 py-1.5">
      כדי ליצור משימה פיזית צריך קודם להגדיר לפחות יום שטח אחד בתקופת הסבב ל: <b>{names.join(", ")}</b>.
      {" "}אם יועץ לא מגיע לבתי הספר, אפשר להסיר אותו מימי השטח.{" "}
      <button type="button" onClick={onGo} className="underline font-semibold">מעבר לימי שטח</button>
    </p>
  );
}

function ConfirmDialog({ title, children, actions, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-confirm-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-md flex flex-col gap-3 text-sm">
        <h2 id="round-confirm-title" className="text-base font-bold text-slate-800">{title}</h2>
        {children}
        <div className="flex flex-wrap gap-2 justify-end pt-1">
          {actions}
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-slate-500 hover:bg-slate-50">ביטול</button>
        </div>
      </div>
    </div>
  );
}

// The card's advisor list(s) a meeting type's advisor comes from (takuma: the גפן list) — what's
// missing when a meeting shows under "ללא יועץ בכרטיס" (meeting_rounds._ADVISOR_LISTS).
const NO_ADVISOR_LISTS = { gefen: ["גפן"], current: ["שוטף"], district: ["מחוז"], takuma: ["גפן"], gefen_current: ["גפן", "שוטף"] };

export default function RoundDashboard({ roundId, onBack, onChanged, guardRef = null }) {
  const { openTask } = useTasks();
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [statusFilter, setStatusFilter] = useState("");
  const [taskConflicts, setTaskConflicts] = useState({ conflicts: [], exceptions: [] });
  const [conflictsOpen, setConflictsOpen] = useState(false);
  const [conflictsSaving, setConflictsSaving] = useState(false);
  const [conflictsError, setConflictsError] = useState("");
  const [exceptionsOpen, setExceptionsOpen] = useState(false);
  const { save: roundSave, modal: conflictsModal } = useRoundSave();
  const [physicalFilter, setPhysicalFilter] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(new Set());
  const [taskDraft, setTaskDraft] = useState(null); // {key, schoolIds, physical, requireAdditional}
  // GET /rounds/{id}/field-days as RoundFieldDays last loaded it: null = still loading, {failed: true}.
  const [fieldDays, setFieldDays] = useState(null);
  const [audienceDiff, setAudienceDiff] = useState(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editing, setEditing] = useState(false);
  const [capacityShort, setCapacityShort] = useState(false); // "שעות ליועצים": some advisor short of time
  const [busy, setBusy] = useState(false);
  // View-only ("הרשאות ניהול" → משימות without "יצירה, שליחה ועריכה"): every action is locked,
  // the same way as while one is running; the server refuses them anyway.
  const canManage = useCanManageTasks();
  const locked = busy || !canManage;
  const [notice, setNotice] = useState("");
  // Schools whose reminder was held because their advisor is short of time that month
  // ("שעות ליועצים"): [{taskId, school_id, school_name, advisors, months, partial}].
  const [capacityHeld, setCapacityHeld] = useState([]);
  const [syncExclusionsOpen, setSyncExclusionsOpen] = useState(false); // "עדכן לפי הסבב" confirm
  const [showNoAdvisor, setShowNoAdvisor] = useState(false); // "ללא יועץ בכרטיס" row expanded
  const [coordinatorChoices, setCoordinatorChoices] = useState([]); // [{taskId, conflicts}] — reminders held for a גפן/שוטף coordinator choice
  const [partsSchool, setPartsSchool] = useState(null); // "התאמת פגישות" window — a school row
  // The four panels (בתי ספר / פגישות / יועצים / משימות): sizes and hidden panels kept per browser.
  const quad = useQuadrantLayout("roundDashboardLayout");

  function load() {
    axios.get(`/rounds/${roundId}`)
      .then(r => { setData(r.data); setLoadError(false); })
      .catch(() => setLoadError(true));
    loadConflicts();
  }
  // What the tasks ask beyond the round and nobody decided on yet, and the exceptions kept.
  function loadConflicts() {
    axios.get(`/rounds/${roundId}/conflicts`).then(r => setTaskConflicts(r.data)).catch(() => {});
  }
  useEffect(() => { load(); }, [roundId]);
  usePolling(() => {
    axios.get(`/rounds/${roundId}`).then(r => { setData(r.data); setLoadError(false); }).catch(() => setLoadError(true));
  }, 60000, true, [roundId]);

  const rnd = data?.round;
  const perMeeting = marksPerMeeting(rnd);
  const schools = data?.schools || [];
  const names = data?.advisor_names || {};
  const totals = data?.totals;
  const counts = totals?.counts || {};
  const taskNames = useMemo(() => Object.fromEntries((data?.tasks || []).map(t => [t.id, t.name])), [data]);

  const stale = schools.filter(s => WAITING.has(s.status) && daysSince(s.request?.sent_at) >= STALE_REQUEST_DAYS);
  // Held because their advisor is short of time — sent again from their own line below.
  const capacityWaiting = schools.filter(s => s.held_task_id);
  const problems = schools.filter(s => s.status === "problem" && !s.held_task_id);
  // Still missing a meeting with no live request asking for it — nothing happens unless a task is made.
  const noRequest = schools.filter(s => s.needs_request);

  // How many schools need each kind of meeting (only kinds with at least one school are shown).
  const byKind = useMemo(() => {
    const out = {};
    for (const s of schools) {
      const e = out[meetingKindOf(s, rnd?.requirement)] ||= { schools: 0, required: 0, booked: 0 };
      e.schools += 1;
      e.required += s.required_count;
      e.booked += s.booked_count;
    }
    return MEETING_KIND_ORDER.filter(k => out[k]?.schools).map(k => ({ kind: k, ...out[k] }));
  }, [schools, rnd]);

  // Each advisor is credited only with the meetings they're in (school_status parts) — not the
  // meeting of the school's other advisor (e.g. the שוטף one of a גפן+שוטף school).
  const byAdvisor = useMemo(() => {
    const out = {};
    for (const s of schools) {
      if (s.status === "not_needed" && !s.parts?.length) continue; // "התאמת פגישות": nothing asked of it
      const parts = s.parts?.length ? s.parts : [{ advisor_ids: s.advisor_ids, required: s.required_count, booked: s.booked_count }];
      const seen = new Set();
      for (const p of parts) {
        for (const aid of p.advisor_ids.length ? p.advisor_ids : ["__none__"]) {
          const e = out[aid] ||= { id: aid, schools: 0, required: 0, booked: 0, untouched: 0, items: [] };
          e.required += p.required;
          e.booked += p.booked;
          // "ללא יועץ בכרטיס": which school, and which card list is empty (none = no service type).
          if (aid === "__none__") {
            const item = e.items.find(i => i.school === s) || e.items[e.items.push({ school: s, types: [] }) - 1];
            if (p.type) item.types.push(p.type);
          }
          if (seen.has(aid)) continue;
          seen.add(aid);
          e.schools += 1;
          if (s.status === "untouched") e.untouched += 1;
        }
      }
    }
    return Object.values(out).sort((a, b) => (b.required - b.booked) - (a.required - a.booked));
  }, [schools]);

  const shown = schools.filter(s =>
    (!statusFilter || (statusFilter === "stale" ? stale.includes(s) : statusFilter === "no_request" ? s.needs_request : s.status === statusFilter))
    && (!physicalFilter || (physicalFilter === "physical") === s.physical)
    && (!query.trim() || `${s.school_name} ${s.symbol || ""} ${s.authority || ""} ${s.city || ""}`.includes(query.trim())),
  );

  // Whether a physical task can start for these schools. A physical task offers each school only
  // its visiting advisors' field days, so each of them (unless removed from field days) needs at
  // least one. Read from the data RoundFieldDays already loaded — a click never waits on the
  // network (that wait, with no feedback, let another button open a remote task meanwhile).
  // Returns {loading} | {missing: [names]} | {} (ready; also when loading failed — the task's own
  // pre-send check reports missing field days then).
  function physicalReadiness(rows) {
    if (!fieldDays) return { loading: true };
    if (fieldDays.failed) return {};
    // Only the advisors who visit (the round's per-school choice, when there is one).
    const visitors = rnd.physical_visitors || {};
    // An advisor of a part with several card advisors isn't required yet: the task's pre-check
    // asks which of them the meeting is for, and then checks the chosen one's field days.
    // The task asks only for the meetings still missing, so an advisor whose meeting is already
    // booked needs no field days for it.
    const neededIds = s => {
      const missing = (s.parts || []).filter(p => p.booked < p.required);
      return missing.length ? [...new Set(missing.flatMap(p => p.advisor_ids))] : s.advisor_ids;
    };
    const wanted = new Set(rows.flatMap(s => (visitors[s.school_id] ? neededIds(s).filter(a => visitors[s.school_id].includes(a)) : neededIds(s))
      .filter(a => !(s.advisor_choice_open_ids || []).includes(a))));
    const missing = (fieldDays.advisors || []).filter(a => wanted.has(a.advisor_id) && !a.exempt && !a.days.length);
    return missing.length ? { missing: missing.map(a => a.name || "יועץ"), missingIds: missing.map(a => a.advisor_id) } : {};
  }

  // A new task in the round — for these schools (a dashboard selection), or with no schools to
  // start from a filter in the task window. A fresh key per opening, so the window is always
  // built from this draft.
  // wholeRound: "צור משימה לסבב" — the task window only lists what each school will be asked.
  function startTask(rows, { physical = false, requireAdditional = false, wholeRound = false } = {}) {
    if (taskDraft) return;
    // The task window splits these schools against the round: already booked → left out,
    // live request from another task of the round → left out unless chosen (also enforced by
    // the server), the rest get a request.
    setTaskDraft({ key: Date.now(), schoolIds: rows.map(s => s.school_id), physical, requireAdditional, wholeRound });
  }

  // "הצג": filters the schools table and scrolls to it — it's far below the summary sections, so
  // filtering alone changed nothing visible. The search and the physical filter are cleared, so
  // every school of this kind is shown.
  function showInTable(filter) {
    setStatusFilter(filter);
    setPhysicalFilter("");
    setQuery("");
    revealAndScroll("schools", "round-schools-title");
  }

  // Brings a panel into view (un-hidden, or shown instead of another panel shown alone) and then
  // scrolls to an element inside it — after the panel has rendered.
  function revealAndScroll(panelKey, elementId, then) {
    quad.reveal(panelKey);
    setTimeout(() => {
      if (then) { then(); return; }
      const el = elementId && document.getElementById(elementId);
      (el || document.getElementById(`quadrant-${panelKey}`))?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 60);
  }

  // Straight to the "הוספת יום" field of the first advisor missing days (RoundFieldDays' input ids).
  function goToFieldDays(advisorIds = []) {
    revealAndScroll("advisors", null, () => focusFieldDay(advisorIds));
  }
  function focusFieldDay(advisorIds) {
    const input = advisorIds.map(id => document.getElementById(`field-day-${id}`)).find(Boolean);
    if (input) {
      input.scrollIntoView({ behavior: "smooth", block: "center" });
      input.focus({ preventScroll: true });
    } else {
      document.getElementById("round-field-days-title")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  async function sendReminders(rows) {
    const byTask = {};
    for (const s of rows) {
      const taskId = s.request?.task_id || s.held_task_id;
      if (taskId) (byTask[taskId] ||= []).push(s.school_id);
    }
    setBusy(true);
    let sent = 0;
    let stillSending = 0;
    const needChoice = []; // [{taskId, conflicts}] — combined גפן+שוטף meetings whose coordinator must be chosen
    const held = [];
    try {
      for (const [taskId, ids] of Object.entries(byTask)) {
        try {
          const r = await axios.post(`/tasks/${taskId}/send`, { only_school_ids: ids });
          sent += r.data?.queued || 0;
          for (const h of r.data?.capacity_held || []) held.push({ ...h, taskId });
        } catch (e) {
          if (e.response?.data?.detail?.send_in_progress) stillSending += ids.length;
          sent += e.response?.data?.detail?.queued || 0;
          const conflicts = e.response?.data?.detail?.coordinator_conflicts || [];
          if (conflicts.length) needChoice.push({ taskId, conflicts });
          for (const h of e.response?.data?.detail?.capacity_held || []) held.push({ ...h, taskId });
        }
      }
      setCapacityHeld(held.filter(h => !h.sent_rest));
      setNotice(`נשלחו ${sent} תזכורות (באותו נוסח של כל משימה, עם קישור חדש).`
        + (stillSending ? ` ${stillSending} בתי ספר לא קיבלו תזכורת כי השליחה הקודמת אליהם עדיין מתבצעת — נסו שוב בעוד כמה דקות.` : "")
        + (needChoice.length ? ` ${needChoice.flatMap(c => c.conflicts).length} בתי ספר ממתינים לבחירה למי לשלוח.` : ""));
      setCoordinatorChoices(needChoice);
      load();
    } finally {
      setBusy(false);
    }
  }

  // "יועץ לסבב" / "אורך לסבב" ("להחיל" of "מה אם") → back to the card: the same apply endpoint with
  // a "reset" change (nothing else changes; its open links go back to the card's advisor / length).
  async function resetRoundPart(school, part, entry) {
    const body = {
      // The card's advisor (the swap's "from") — still there even if the round's one left the org.
      advisor_id: Object.keys(entry.advisor_swap || {})[0] || school.advisor_ids?.[0],
      month: Object.keys(entry.lengths || {})[0] || Object.keys(entry.months || {})[0] || "",
      changes: [{ kind: "reset", school_id: school.school_id, part }],
    };
    setBusy(true);
    try {
      const p = await axios.post(`/rounds/${roundId}/capacity/apply`, body);
      const r = await axios.post(`/rounds/${roundId}/capacity/apply`, {
        ...body, confirm: true, seen: p.data.seen, seen_drops: (p.data.preview.drops || []).map(d => d.id),
      });
      setNotice(`${school.school_name}: חזר ליועץ ולאורך שבכרטיס.${r.data.links_updated ? ` ${r.data.links_updated} בקשות שכבר נשלחו עודכנו.` : ""}`);
      load();
    } catch (e) {
      setNotice(e.response?.data?.detail?.message || "הפעולה נכשלה — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  // "לשלוח עכשיו רק את שאר הפגישות": a held school that also has a meeting with an advisor who
  // isn't short gets only that one now (capacity_mode send_rest); the rest waits.
  async function sendRestNow() {
    const byTask = {};
    for (const h of capacityHeld) if (h.partial) (byTask[h.taskId] ||= []).push(h.school_id);
    setBusy(true);
    let sent = 0;
    try {
      for (const [taskId, ids] of Object.entries(byTask)) {
        try {
          const r = await axios.post(`/tasks/${taskId}/send`, { only_school_ids: ids, capacity_mode: "send_rest" });
          sent += r.data?.queued || 0;
        } catch (e) {
          sent += e.response?.data?.detail?.queued || 0;
        }
      }
      setCapacityHeld(prev => prev.filter(h => !h.partial));
      setNotice(`נשלחו ${sent} תזכורות עם שאר הפגישות בלבד. הפגישות עם היועץ שחסר לו זמן עדיין לא נשלחו.`);
      load();
    } finally {
      setBusy(false);
    }
  }

  // After the coordinator choice is saved (TaskCoordinatorChoiceModal), the held reminders go out.
  async function sendAfterCoordinatorChoice(taskId, ids) {
    setCoordinatorChoices(prev => prev.slice(1));
    try {
      const r = await axios.post(`/tasks/${taskId}/send`, { only_school_ids: ids });
      setNotice(`נשלחו ${r.data?.queued || 0} תזכורות נוספות אחרי הבחירה למי לשלוח.`);
    } catch (e) {
      const detail = e.response?.data?.detail;
      setNotice(detail?.message || (typeof detail === "string" ? detail : "השליחה נכשלה — נסו שוב."));
    }
    load();
  }

  // Live tasks that still ask for meetings the round leaves to their advisor (GET /rounds/{id} →
  // missing_round_exclusions). The update ADDS the round's list to the task's: a task that
  // deliberately excludes more advisors than the round keeps them.
  const tasksWithOtherExclusions = (data?.tasks || []).filter(t => t.missing_round_exclusions);

  function withRoundExclusions(taskExclusions) {
    const out = { ...(taskExclusions || {}) };
    for (const [id, types] of Object.entries(rnd.advisor_exclusions || {})) {
      const cur = out[id] || [];
      out[id] = cur.includes("all") || types.includes("all") ? ["all"] : [...new Set([...cur, ...types])];
    }
    return out;
  }

  async function syncTaskExclusions() {
    setBusy(true);
    let failed = 0;
    let removed = 0;
    for (const t of tasksWithOtherExclusions) {
      try {
        const r = await axios.patch(`/tasks/${t.id}/advisor-exclusions`, { advisor_exclusions: withRoundExclusions(t.advisor_exclusions) });
        removed += r.data?.removed_requests || 0;
      } catch {
        failed += 1;
      }
    }
    setSyncExclusionsOpen(false);
    setBusy(false);
    load();
    onChanged?.();
    setNotice(failed
      ? `העדכון נכשל ב-${failed} משימות — נסו שוב.`
      : `הרשימה עודכנה ב-${tasksWithOtherExclusions.length} משימות${removed ? `, ו-${removed} בקשות הוסרו מקישורים שכבר נשלחו` : ""}.`);
  }

  async function patchRound(patch) {
    setBusy(true);
    await roundSave(
      resolutions => axios.patch(`/rounds/${roundId}`, { ...patch, conflict_resolutions: resolutions }),
      () => { load(); onChanged?.(); },
      () => setNotice("השמירה נכשלה — נסו שוב."),
    );
    setBusy(false);
  }

  async function resolveConflicts(resolutions) {
    setConflictsSaving(true);
    setConflictsError("");
    try {
      await axios.post(`/rounds/${roundId}/conflicts/resolve`, { resolutions });
      setConflictsOpen(false);
      load();
      onChanged?.();
    } catch {
      setConflictsError("השמירה נכשלה — נסו שוב.");
    } finally {
      setConflictsSaving(false);
    }
  }

  async function returnToRound(schoolId) {
    setBusy(true);
    try {
      await axios.post(`/rounds/${roundId}/membership-decision`, { school_ids: [schoolId], keep: true });
      load();
      onChanged?.();
    } catch {
      setNotice("ההחזרה לסבב נכשלה — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  async function removeException(e) {
    setBusy(true);
    try {
      await axios.post(`/rounds/${roundId}/exceptions/remove`, { task_id: e.task_id, school_id: e.school_id });
      load();
    } catch {
      setNotice("ביטול החריג נכשל — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  // A round "לפי תוכנית": take these schools' numbers from their cards again (the card changed).
  async function refreshPlan(schoolIds) {
    setBusy(true);
    await roundSave(
      resolutions => axios.post(`/rounds/${roundId}/plan-refresh`, { school_ids: schoolIds, conflict_resolutions: resolutions }),
      () => { load(); onChanged?.(); setNotice(`המספרים עודכנו מהכרטיס עבור ${schoolIds.length} בתי ספר.`); },
      () => setNotice("העדכון מהכרטיס נכשל — נסו שוב."),
    );
    setBusy(false);
  }

  // The manager may always count a meeting the round's rule leaves out (nobody is asked to).
  async function decideMeeting(meetingId, counts) {
    setBusy(true);
    try {
      await axios.post(`/rounds/${roundId}/meeting-decision`, { meeting_id: meetingId, counts });
      load();
      onChanged?.();
    } catch {
      setNotice("שמירת ההחלטה נכשלה — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  function excludeSelected() {
    const ids = new Set([...(rnd.excluded_school_ids || []), ...selected]);
    setSelected(new Set());
    patchRound({ excluded_school_ids: [...ids] });
  }

  async function previewAudience() {
    setBusy(true);
    try {
      const r = await axios.post(`/rounds/${roundId}/audience-preview`);
      setAudienceDiff(r.data);
    } catch {
      setNotice("בדיקת הרשימה נכשלה — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  async function applyAudience() {
    setBusy(true);
    await roundSave(
      resolutions => axios.post(`/rounds/${roundId}/audience-apply`, {
        add_ids: audienceDiff.added.map(s => s.school_id), remove_ids: audienceDiff.removed.map(s => s.school_id),
        conflict_resolutions: resolutions,
      }),
      () => { setAudienceDiff(null); load(); onChanged?.(); },
      () => { setAudienceDiff(null); setNotice("עדכון הרשימה נכשל — נסו שוב."); },
    );
    setBusy(false);
  }

  async function deleteRound() {
    await axios.delete(`/rounds/${roundId}`);
    onChanged?.();
    onBack();
  }

  function exportExcel() {
    const rows = schools.map(s => ({
      "בית ספר": s.school_name, "סמל": s.symbol, "בעלות": s.authority, "מחוז": s.district, "עיר": s.city,
      "מצב": ROUND_STATUS_META[s.status]?.label, "בעיה": ROUND_PROBLEM_LABELS[s.problem] || "",
      "פגישה נדרשת": s.required_types.map(t => MEETING_SERVICE_TYPE_LABELS[t]).join(" · "),
      "נקבעו/נדרשו": `${s.booked_count}/${s.required_count}`,
      "תאריכי פגישות": s.meetings.map(m => formatDateDMY(m.date)).join(", "),
      "יועץ": s.advisor_ids.map(id => names[id]).filter(Boolean).join(", "),
      "פיזי": s.physical ? "כן" : "",
      "משימה": taskNames[s.request?.task_id] || "",
      "נשלחה בקשה": s.request?.sent_at ? formatDateDMY(s.request.sent_at.slice(0, 10)) : "",
    }));
    const ws = XLSX.utils.json_to_sheet(rows);
    ws["!views"] = [{ RTL: true }];
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, "סבב");
    XLSX.writeFile(wb, `${rnd.name}.xlsx`);
  }

  if (loadError && !data) {
    return (
      <div dir="rtl" role="alert" className="text-sm text-red-600">
        טעינת הסבב נכשלה. <button type="button" className="underline" onClick={load}>נסו שוב</button>
        {" · "}<button type="button" className="underline" onClick={onBack}>חזרה</button>
      </div>
    );
  }
  if (!data) return <div dir="rtl" role="status" aria-label="טוען סבב" className="text-sm text-slate-400">טוען...</div>;

  const autoOf = state => Object.entries(rnd.auto_removed || {}).filter(([, e]) => e.state === state).map(([id, e]) => ({ school_id: id, ...e }));
  const autoUndecided = autoOf("removed");
  const autoConfirmed = autoOf("confirmed");
  const autoKept = autoOf("kept");
  const pct = totals.required ? Math.round((totals.booked / totals.required) * 100) : 0;
  const allShownSelected = shown.length > 0 && shown.every(s => selected.has(s.school_id));
  const selectedRows = schools.filter(s => selected.has(s.school_id));
  // Physical or remote task by where the school's MISSING meetings are held (location_need): a school
  // marked physical whose visiting advisor already booked needs only a remote meeting now.
  // A round marking each meeting needs one task for all: each request is sent in person or remote by its own mark.
  const needsPhysical = s => !perMeeting && (s.location_need ? s.location_need === "physical" : s.physical);
  // "צור משימה לסבב": a school held for its advisor's time already has its task — it's sent from
  // "שלח להם עכשיו" in "מה עושים עכשיו", never put into a second task.
  const toRequest = noRequest.filter(s => !s.held_task_id);
  const physicalNoRequest = toRequest.filter(needsPhysical);
  const remoteNoRequest = toRequest.filter(s => !needsPhysical(s));
  const excludedNames = (data.excluded_school_ids || []).length;
  const physicalNoRequestReady = physicalReadiness(physicalNoRequest);
  // A round asking 2+ meetings per school: a school that holds some of them asks for another one.
  const askAdditional = rnd.plan_mode !== "plan" && (rnd.requirement?.count_per_school || 1) > 1;
  const selectedAllPhysical = selectedRows.length > 0 && selectedRows.every(needsPhysical);
  const selectedMixed = selectedRows.some(needsPhysical) && !selectedAllPhysical;
  const selectedReady = selectedAllPhysical ? physicalReadiness(selectedRows) : {};
  const ACTION_BTN = "text-xs px-3 py-1.5 rounded-lg bg-blue-600 text-white disabled:opacity-50 disabled:cursor-not-allowed";
  const planChanged = schools.filter(s => s.plan?.changed);
  const planMissing = schools.filter(s => s.problem === "missing_plan");
  const advisorCount = byAdvisor.filter(a => a.id !== "__none__").length;
  const selfScheduling = Object.entries(rnd.advisor_exclusions || {});

  return (
    <div dir="rtl" className="flex flex-col gap-5">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <button type="button" onClick={onBack} className="text-xs text-blue-600 hover:underline mb-1">→ כל הסבבים</button>
          <h2 className="text-lg font-bold text-slate-800">
            {rnd.name}
            {rnd.status === "closed" && <span className="mr-2 text-xs font-medium bg-slate-100 text-slate-500 rounded-full px-2 py-0.5">סגור</span>}
          </h2>
          <p className="text-sm text-slate-500">
            <bdi>{formatDateDMY(rnd.start_date)}</bdi>–<bdi>{formatDateDMY(rnd.end_date)}</bdi> · {requirementLabel(rnd.requirement, rnd.plan_mode)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {!canManage && (
            <span className="text-xs px-3 py-2 rounded-xl bg-slate-100 text-slate-600" role="note">צפייה בלבד — אין לך הרשאה ליצור, לשלוח או לערוך בסבב</span>
          )}
          {canManage && <>
          <button type="button" disabled={locked} onClick={() => startTask([])} className="btn-blue text-sm px-4 py-2 disabled:opacity-50 disabled:cursor-not-allowed">+ משימה חדשה בסבב</button>
          {rnd.criteria && <button type="button" disabled={locked} onClick={previewAudience} className="text-sm px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200">עדכון רשימת בתי הספר</button>}
          <button type="button" onClick={() => setEditing(true)} className="text-sm px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200">עריכת הסבב</button>
          {rnd.plan_mode === "plan" && (
            // Straight to the "ימי שטח" board; saving goes through the round's approval window as usual.
            <button type="button" onClick={() => setEditing("fielddays")} className="text-sm px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200">עריכת ימי השטח</button>
          )}
          </>}
          <button type="button" onClick={exportExcel} className="text-sm px-3 py-2 rounded-xl bg-green-50 text-green-700 border border-green-200 hover:bg-green-100">ייצוא לאקסל</button>
          {canManage && <>
          <button type="button" disabled={locked} onClick={() => patchRound({ status: rnd.status === "closed" ? "active" : "closed" })} className="text-sm px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200">
            {rnd.status === "closed" ? "פתיחה מחדש" : "סגירת הסבב"}
          </button>
          <button type="button" onClick={() => setConfirmDelete(true)} className="text-sm px-3 py-2 rounded-xl text-red-600 hover:bg-red-50">מחיקה</button>
          </>}
        </div>
      </div>

      {notice && (
        <p role="status" className="text-sm bg-blue-50 text-blue-800 rounded-lg px-3 py-2 flex justify-between">
          {notice}<button type="button" aria-label="סגירת ההודעה" onClick={() => setNotice("")}>✕</button>
        </p>
      )}

      {capacityHeld.length > 0 && (
        <div role="alert" className="rounded-lg border border-red-300 bg-red-50 px-3 py-2 flex flex-col gap-2 text-sm text-red-900">
          <span className="flex justify-between gap-2">
            <span>
              <b>{capacityHeld.length}</b> בתי ספר לא קיבלו תזכורת, כי ליועץ שלהם חסר זמן ביומן בחודש הזה:{" "}
              {capacityHeld.map(h => `${h.school_name} (${(h.advisors || []).filter(Boolean).join(", ") || "יועץ"} · ${(h.months || []).map(m => MONTH_NAMES[m] || m).join(", ")})`).join("; ")}.
            </span>
            <button type="button" aria-label="סגירת ההודעה" onClick={() => setCapacityHeld([])}>✕</button>
          </span>
          <span className="flex flex-wrap gap-2">
            <button type="button" className={ACTION_BTN}
              onClick={() => revealAndScroll("advisors", "round-capacity")}>
              לאפשר בכל זאת
            </button>
            {capacityHeld.some(h => h.partial) && (
              <button type="button" disabled={locked} className={ACTION_BTN} onClick={sendRestNow}>
                לשלוח עכשיו רק את שאר הפגישות ({capacityHeld.filter(h => h.partial).length} בתי ספר)
              </button>
            )}
          </span>
        </div>
      )}

      {autoUndecided.length > 0 && (
        <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 flex flex-col gap-2 text-sm text-amber-900">
          <span><b>{autoUndecided.length}</b> בתי ספר יצאו מהסבב כי הפרטים שלהם השתנו. לא נשלחות אליהם תזכורות והקישורים שלהם חסומים.</span>
          <RoundMembershipList roundId={roundId} items={autoUndecided} onDecided={() => { load(); onChanged?.(); }} />
        </div>
      )}
      {(autoConfirmed.length > 0 || autoKept.length > 0) && (
        <details className="text-xs text-slate-600">
          <summary className="cursor-pointer">בתי ספר שפרטיהם השתנו: {autoConfirmed.length} הוצאו, {autoKept.length} הוחזרו לסבב</summary>
          <ul className="flex flex-col gap-1 mt-1">
            {autoConfirmed.map(s => (
              <li key={s.school_id} className="flex flex-wrap items-center gap-2">
                <span>{s.name} — הוצא ({membershipReasons(s.reasons)})</span>
                <button type="button" disabled={locked} onClick={() => returnToRound(s.school_id)} className="text-blue-700 underline disabled:opacity-50">החזר לסבב כפי שהיה</button>
              </li>
            ))}
            {autoKept.map(s => <li key={s.school_id}>{s.name} — נשאר בסבב לפי החלטה ({membershipReasons(s.reasons)})</li>)}
          </ul>
        </details>
      )}
      {capacityShort && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
          <span><b>לחלק מהיועצים חסר זמן לפגישות בסבב.</b> בתי ספר עלולים לא למצוא מועד פנוי.</span>
          <button type="button" onClick={() => revealAndScroll("advisors", "round-capacity")}
            className="text-xs px-3 py-1.5 rounded-lg bg-red-600 text-white hover:bg-red-700">לפרטים</button>
        </div>
      )}
      {taskConflicts.conflicts.length > 0 && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
          <span><b>בעיות: {taskConflicts.conflicts.length}</b> — במשימות של הסבב יש בתי ספר או פגישות שהסבב כבר לא כולל. עד שתאשרו, לא נשלחות עליהם תזכורות והקישורים שלהם חסומים.</span>
          <button type="button" onClick={() => setConflictsOpen(true)} className="text-xs px-3 py-1.5 rounded-lg bg-red-600 text-white hover:bg-red-700">להציג</button>
        </div>
      )}
      {taskConflicts.exceptions.length > 0 && (
        <div className="rounded-lg border border-violet-200 bg-violet-50 px-3 py-2 text-sm text-violet-900 flex flex-col gap-1">
          <button type="button" aria-expanded={exceptionsOpen} onClick={() => setExceptionsOpen(o => !o)} className="text-right font-medium hover:underline">
            {exceptionsOpen ? "▾" : "◂"} חריגים מהסבב: {taskConflicts.exceptions.length} (נשארו במשימות לפי החלטה, ולא נספרים בסבב)
          </button>
          {exceptionsOpen && (
            <ul className="flex flex-col gap-1">
              {taskConflicts.exceptions.map(e => (
                <li key={`${e.task_id}-${e.school_id || "*"}`} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span>{e.school_name ? `${e.school_name}${e.symbol ? ` (${e.symbol})` : ""} · ` : ""}{e.task_name} · {e.kinds.map(k => EXCEPTION_KIND_LABELS[k]).join(", ")}</span>
                  <button type="button" disabled={locked} onClick={() => removeException(e)} className="text-violet-800 underline disabled:opacity-50">בטל חריג (התאם לסבב)</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {planChanged.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          <span>תוכנית העבודה בכרטיס השתנתה אחרי יצירת הסבב ב-{planChanged.length} בתי ספר ({planChanged.slice(0, 5).map(s => s.school_name).join(", ")}{planChanged.length > 5 ? "…" : ""}). הסבב עדיין סופר לפי המספרים הקודמים.</span>
          <button type="button" disabled={locked} onClick={() => refreshPlan(planChanged.map(s => s.school_id))}
            className="text-xs px-2.5 py-1 rounded-md border border-amber-400 bg-white hover:bg-amber-100 disabled:opacity-50">עדכן את כולם מהכרטיס</button>
        </div>
      )}
      {planMissing.length > 0 && (
        <p role="alert" className="text-sm rounded-lg bg-red-50 text-red-700 px-3 py-2">
          ל-{planMissing.length} בתי ספר בסבב חסר מספר פגישות (אין להם תוכנית בכרטיס) — הם לא נספרים ולא יקבלו בקשה. אפשר להגדיר להם תוכנית בכרטיס ואז "עדכן מהכרטיס", או למלא מספר ב"עריכת הסבב" ← "מי צריך כמה".
        </p>
      )}


      {counts.advisor_pending > 0 && (
        <p className="text-sm rounded-lg bg-orange-50 text-orange-800 px-3 py-2">
          ל-{counts.advisor_pending} בתי ספר בסבב היועץ המלווה טרם הוגדר — הם לא יקבלו בקשה לקביעת פגישה עד שיוגדר להם יועץ בכרטיס בית הספר. ברגע שיוגדר יועץ, הם יופיעו כ"טרם טופל" ואפשר יהיה לשלוח להם בקשה.
        </p>
      )}

      <RoundQuadrants control={quad} panels={[
        {
          key: "schools", title: "בתי ספר",
          tiles: (<>
            <QuadrantTile label="בתי ספר בסבב" value={totals.schools} sub={excludedNames ? `${excludedNames} הוחרגו` : null} />
            <QuadrantTile label="טרם טופלו" value={counts.untouched || 0} tone={counts.untouched ? "text-slate-800" : "text-emerald-700"} />
            <QuadrantTile label="ממתינים לקביעה" value={(counts.requested || 0) + (counts.opened || 0)} tone="text-sky-700" />
            <QuadrantTile label="בעיות" value={counts.problem || 0} tone={counts.problem ? "text-red-600" : "text-slate-800"} />
            {counts.advisor_pending > 0 && <QuadrantTile label="יועץ מלווה טרם הוגדר" value={counts.advisor_pending} tone="text-orange-700" />}
          </>),
          body: (
            <div className="flex flex-col gap-4">
              <div>
                <div className="flex h-3 rounded-full overflow-hidden bg-slate-100" role="img"
                  aria-label={ROUND_STATUS_ORDER.map(st => `${ROUND_STATUS_META[st].label}: ${counts[st] || 0}`).join(", ")}>
                  {ROUND_STATUS_ORDER.map(st => counts[st] ? (
                    <div key={st} className={ROUND_STATUS_META[st].bar} style={{ width: `${(counts[st] / Math.max(totals.schools, 1)) * 100}%` }} />
                  ) : null)}
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 mt-2 text-xs">
                  {ROUND_STATUS_ORDER.map(st => (
                    <button key={st} type="button" onClick={() => setStatusFilter(statusFilter === st ? "" : st)}
                      className={`flex items-center gap-1.5 ${statusFilter === st ? "font-bold" : ""}`}>
                      <span aria-hidden="true" className={`inline-block w-2.5 h-2.5 rounded-full ${ROUND_STATUS_META[st].bar}`} />
                      {ROUND_STATUS_META[st].label}: {counts[st] || 0}
                    </button>
                  ))}
                </div>
              </div>
              <section aria-labelledby="round-schools-title" className="flex flex-col gap-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <h4 id="round-schools-title" className="font-bold text-slate-800 text-sm">בתי הספר ({shown.length})</h4>
                  <div className="flex flex-wrap gap-2 items-center">
                    <label htmlFor="round-search" className="sr-only">חיפוש בית ספר</label>
                    <input id="round-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש..." className="text-sm border border-slate-300 rounded-lg px-3 py-1.5" />
                    <label htmlFor="round-status-filter" className="sr-only">סינון לפי מצב</label>
                    <select id="round-status-filter" value={statusFilter} onChange={e => setStatusFilter(e.target.value)} className="text-sm border border-slate-300 rounded-lg px-2 py-1.5">
                      <option value="">כל המצבים</option>
                      {ROUND_STATUS_ORDER.map(st => <option key={st} value={st}>{ROUND_STATUS_META[st].label}</option>)}
                      <option value="stale">ממתינים {STALE_REQUEST_DAYS}+ ימים</option>
                      <option value="no_request">חסרה פגישה ולא נשלחה בקשה</option>
                    </select>
                    {(rnd.physical_school_ids || []).length > 0 && (
                      <>
                        <label htmlFor="round-physical-filter" className="sr-only">סינון לפי מיקום</label>
                        <select id="round-physical-filter" value={physicalFilter} onChange={e => setPhysicalFilter(e.target.value)} className="text-sm border border-slate-300 rounded-lg px-2 py-1.5">
                          <option value="">פיזי ומרחוק</option>
                          <option value="physical">פיזי בלבד</option>
                          <option value="remote">מרחוק בלבד</option>
                        </select>
                      </>
                    )}
                  </div>
                </div>
                {selected.size > 0 && (
                  <div className="flex flex-col gap-1 bg-blue-50 rounded-lg px-3 py-2 text-sm">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span>{selected.size} נבחרו</span>
                      <button type="button" disabled={locked || selectedReady.loading || !!selectedReady.missing}
                        aria-describedby={selectedReady.missing ? "round-selected-missing" : selectedMixed ? "round-selected-mixed" : undefined}
                        onClick={() => startTask(selectedRows, { physical: selectedAllPhysical })} className={ACTION_BTN}>
                        {selectedReady.loading ? "בודק ימי שטח…" : "צור משימה לנבחרים"}
                      </button>
                      <button type="button" disabled={locked} onClick={excludeSelected} className="text-xs px-3 py-1.5 rounded-lg bg-white border border-slate-300 disabled:opacity-50 disabled:cursor-not-allowed">החרג מהסבב</button>
                      <button type="button" onClick={() => setSelected(new Set())} className="text-xs text-slate-500 hover:underline">ניקוי בחירה</button>
                    </div>
                    {selectedReady.missing && (
                      <FieldDaysMissingNote id="round-selected-missing" names={selectedReady.missing} onGo={() => goToFieldDays(selectedReady.missingIds)} />
                    )}
                    {selectedMixed && (
                      <p id="round-selected-mixed" className="text-xs text-slate-600">
                        בבחירה יש בתי ספר שחסרה להם פגישה פיזית ובתי ספר שחסרה להם רק פגישה מרחוק — המשימה תהיה מרחוק, ובתי הספר שצריכים פגישה פיזית יסומנו בחלון המשימה וידולגו כברירת מחדל.
                        ליצירת משימה פיזית בחרו רק בתי ספר פיזיים (סינון "פיזי בלבד").
                      </p>
                    )}
                  </div>
                )}
                <div className="border border-slate-400 rounded-xl bg-white shadow-sm">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-100 text-slate-700 sticky top-0 z-10 [&_th]:border-b [&_th]:border-slate-400">
                      <tr>
                        <th scope="col" className="px-3 py-2 w-8">
                          <input type="checkbox" aria-label="בחירת כל המוצגים" checked={allShownSelected} className="accent-blue-600"
                            onChange={() => setSelected(prev => {
                              const next = new Set(prev);
                              for (const s of shown) allShownSelected ? next.delete(s.school_id) : next.add(s.school_id);
                              return next;
                            })} />
                        </th>
                        <th scope="col" className="text-right px-3 py-2">בית ספר</th>
                        <th scope="col" className="text-right px-3 py-2">מצב</th>
                        <th scope="col" className="text-right px-3 py-2">פגישה נדרשת</th>
                        <th scope="col" className="text-right px-3 py-2">פגישות</th>
                        <th scope="col" className="text-right px-3 py-2">יועץ</th>
                        <th scope="col" className="text-right px-3 py-2">בקשה</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200">
                      {shown.map(s => (
                        <tr key={s.school_id} className={selected.has(s.school_id) ? "bg-blue-50/40" : ""}>
                          <td className="px-3 py-2">
                            <input type="checkbox" aria-label={`בחירת ${s.school_name}`} checked={selected.has(s.school_id)} className="accent-blue-600"
                              onChange={() => setSelected(prev => { const n = new Set(prev); n.has(s.school_id) ? n.delete(s.school_id) : n.add(s.school_id); return n; })} />
                          </td>
                          <td className="px-3 py-2">
                            <a href={`/school/${s.school_id}`} target="_blank" rel="noreferrer" className="text-slate-800 hover:underline">{s.school_name}</a>
                            {s.physical && <span className="mr-1.5 text-[10px] bg-violet-50 text-violet-700 rounded-full px-1.5 py-0.5">פיזי</span>}
                            <span className="block text-[11px] text-slate-400">{[s.authority, s.city].filter(Boolean).join(" · ")}</span>
                            {Object.entries((rnd.part_additions || {})[s.school_id] || {}).map(([part, e]) => (
                              <span key={`add-${part}`} className="block text-[11px] text-blue-800 mt-0.5">
                                {PLAN_PART_LABELS[part] || part}: נוסף לסבב (לא בכרטיס) — {(e.advisor_ids || []).map(id => names[id] || "יועץ").join(", ")}
                              </span>
                            ))}
                            {Object.entries((rnd.school_plan || {})[s.school_id] || {}).filter(([, e]) => e && (e.advisor_swap || e.lengths)).map(([part, e]) => (
                              <span key={part} className="block text-[11px] text-blue-800 mt-0.5">
                                {PLAN_PART_LABELS[part] || part}:
                                {e.advisor_swap && ` יועץ לסבב — ${Object.values(e.advisor_swap).map(id => names[id] || "יועץ אחר").join(", ")}`}
                                {e.lengths && ` · אורך לסבב — ${Object.entries(e.lengths).map(([m, n]) => `${MONTH_NAMES[m] || m} ${n} דק'`).join(", ")}`}
                                {" "}
                                <button type="button" disabled={locked} onClick={() => resetRoundPart(s, part, e)} className="underline text-blue-700 disabled:opacity-50">לחזור לכרטיס</button>
                              </span>
                            ))}
                          </td>
                          <td className="px-3 py-2">
                            <span className={`text-xs rounded-full px-2 py-0.5 ${ROUND_STATUS_META[s.status].chip}`}>{ROUND_STATUS_META[s.status].label}</span>
                            {s.problem && <span className="block text-[11px] text-red-600 mt-0.5">{ROUND_PROBLEM_LABELS[s.problem] || s.problem}</span>}
                          </td>
                          <td className="px-3 py-2 text-xs">
                            {s.required_types.map(t => MEETING_SERVICE_TYPE_LABELS[t]).join(" · ") || "—"}
                            {s.excluded_parts?.length > 0 && (
                              <span className="block text-[11px] text-slate-500">
                                <span className="bg-slate-100 text-slate-700 rounded-full px-1.5 py-0.5 ml-1">התאמה אישית</span>
                                לא נדרשת: {s.excluded_parts.map(p => PLAN_PART_LABELS[p] || p).join(", ")}
                              </span>
                            )}
                            {canManage && s.part_options?.length > 0 && (
                              <button type="button" onClick={() => setPartsSchool(s)} className="block text-[11px] text-blue-700 hover:underline mt-0.5">
                                התאמת פגישות
                              </button>
                            )}
                            {(s.required_count > 1 || s.plan) && <span className="text-slate-500"> ({s.booked_count}/{s.required_count})</span>}
                            {s.plan && Object.entries(s.plan.parts).map(([part, p]) => (
                              <span key={part} className="block text-[11px] text-slate-500">
                                {PLAN_PART_LABELS[part]}: {p.missing ? <span className="text-red-600">חסר מספר</span> : <>
                                  {p.required} בסבב
                                  {p.carried > 0 && (p.offer
                                    ? <span className="text-amber-700"> · כולל {p.carried} שלא התקיימו</span>
                                    : <span className="text-slate-500"> · {p.carried} חסרות מלפני הסבב, לא נכללו</span>)}
                                </>}
                                {p.changed && (
                                  <button type="button" disabled={locked} onClick={() => refreshPlan([s.school_id])}
                                    className="mr-1 text-blue-700 hover:underline disabled:opacity-50">הכרטיס השתנה — עדכן</button>
                                )}
                              </span>
                            ))}
                          </td>
                          <td className="px-3 py-2 text-xs">
                            {s.meetings.length ? s.meetings.map(m => (
                              <span key={m.id} className="block whitespace-nowrap">
                                <bdi>{formatDateDMY(m.date)}</bdi> · {MEETING_SERVICE_TYPE_LABELS[m.service_type] || ""}{m.status === "completed" ? " ✓" : ""}
                                <span className="text-slate-400"> ({m.via_link ? "לינק" : "צוות"})</span>
                              </span>
                            )) : "—"}
                            {(s.uncounted_meetings || []).map(m => (
                              <span key={m.id} className="block text-slate-500">
                                <bdi>{formatDateDMY(m.date)}</bdi>: {m.decided ? "החלטתם לא לספור" : "פגישה קצרה, לא נספרה"}{m.actual > 0 ? ` (${m.actual} דק׳)` : m.planned ? ` (${m.planned} דק׳)` : ""}{" "}
                                <button type="button" disabled={locked} onClick={() => decideMeeting(m.id, true)} className="text-blue-700 hover:underline disabled:opacity-50">לספור בכל זאת</button>
                              </span>
                            ))}
                          </td>
                          <td className="px-3 py-2 text-xs">{s.advisor_ids.map(id => names[id]).filter(Boolean).join(", ") || <span className="text-red-600">אין</span>}</td>
                          <td className="px-3 py-2 text-xs">
                            {s.request ? (
                              <>
                                <button type="button" className="text-blue-700 hover:underline" onClick={() => openTask(s.request.task_id)}>{taskNames[s.request.task_id] || "משימה"}</button>
                                {s.request.sent_at && <span className="block text-slate-500">נשלחה לפני {daysSince(s.request.sent_at)} ימים</span>}
                              </>
                            ) : "—"}
                          </td>
                        </tr>
                      ))}
                      {shown.length === 0 && (
                        <tr><td colSpan={7} className="px-3 py-6 text-center text-slate-400">אין בתי ספר להצגה</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
                {excludedNames > 0 && (
                  <p className="text-xs text-slate-500">
                    {excludedNames} בתי ספר הוחרגו מהסבב.{" "}
                    <button type="button" className="text-blue-600 hover:underline" disabled={locked} onClick={() => patchRound({ excluded_school_ids: [] })}>החזר את כולם לסבב</button>
                  </p>
                )}
              </section>
            </div>
          ),
        },
        {
          key: "meetings", title: "פגישות",
          tiles: (<>
            <QuadrantTile label="פגישות נקבעו" value={`${totals.booked}/${totals.required}`} sub={`${pct}%`} tone="text-emerald-700" />
            <QuadrantTile label="התקיימו" value={totals.done_meetings} />
            {byKind.filter(k => k.kind !== "missing").map(k => (
              <QuadrantTile key={k.kind} label={meetingKindLabel(k.kind, rnd.requirement)} value={`${k.booked}/${k.required}`} sub={`${k.schools} בתי ספר`} />
            ))}
          </>),
          body: (
            <div className="flex flex-col gap-3">
              {byKind.length === 0 ? <p className="text-sm text-slate-500">אין פגישות נדרשות בסבב.</p> : (
                <div className="border border-slate-400 rounded-xl bg-white shadow-sm overflow-x-auto">
                  <table className="w-full text-sm">
                    <caption className="sr-only">פגישות לפי סוג</caption>
                    <thead className="bg-slate-100 text-slate-700 [&_th]:border-b [&_th]:border-slate-400">
                      <tr>
                        <th scope="col" className="text-right px-3 py-2">סוג פגישה</th>
                        <th scope="col" className="text-right px-3 py-2">בתי ספר</th>
                        <th scope="col" className="text-right px-3 py-2">נדרשו</th>
                        <th scope="col" className="text-right px-3 py-2">נקבעו</th>
                        <th scope="col" className="text-right px-3 py-2">חסרות</th>
                        <th scope="col" className="text-right px-3 py-2 w-32">התקדמות</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200">
                      {byKind.map(k => (
                        <tr key={k.kind} className={k.kind === "missing" ? "bg-red-50/50" : ""}>
                          <td className="px-3 py-2">{meetingKindLabel(k.kind, rnd.requirement)}</td>
                          <td className="px-3 py-2">{k.schools}</td>
                          <td className="px-3 py-2">{k.kind === "missing" ? "—" : k.required}</td>
                          <td className="px-3 py-2">{k.kind === "missing" ? "—" : k.booked}</td>
                          <td className="px-3 py-2 font-semibold">{k.kind === "missing" ? "—" : Math.max(k.required - k.booked, 0)}</td>
                          <td className="px-3 py-2">
                            {k.kind !== "missing" && (
                              <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                                <div className="h-full bg-emerald-500" style={{ width: `${k.required ? (k.booked / k.required) * 100 : 0}%` }} />
                              </div>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ),
        },
        {
          key: "advisors", title: "יועצים",
          tiles: (<>
            <QuadrantTile label="יועצים בסבב" value={advisorCount} />
            <QuadrantTile label="קובעים לעצמם" value={selfScheduling.length} tone="text-violet-700"
              title={selfScheduling.map(([id, t]) => `${names[id] || "יועץ"} — ${exclusionTypesLabel(t)}`).join("\n") || undefined} />
            {capacityShort && <QuadrantTile label="שעות ליועצים" value="חסר זמן" tone="text-red-600" />}
          </>),
          body: (
            <div className="flex flex-col gap-5">
              {selfScheduling.length > 0 && (
                <p className="text-xs text-violet-700">
                  קובעים לעצמם (לא נשלחת בקשה):{" "}
                  {selfScheduling.map(([id, t]) => `${names[id] || "יועץ"} — ${exclusionTypesLabel(t)}`).join(" · ")}
                </p>
              )}
              <section aria-labelledby="round-advisors-title">
                <h4 id="round-advisors-title" className="font-bold text-slate-800 text-sm mb-2">לפי יועץ</h4>
                <div className="border border-slate-400 rounded-xl bg-white shadow-sm overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-100 text-slate-700 [&_th]:border-b [&_th]:border-slate-400">
                      <tr>
                        <th scope="col" className="text-right px-3 py-2">יועץ</th>
                        <th scope="col" className="text-right px-3 py-2">בתי ספר</th>
                        <th scope="col" className="text-right px-3 py-2">נקבעו / נדרשו</th>
                        <th scope="col" className="text-right px-3 py-2">נותרו</th>
                        <th scope="col" className="text-right px-3 py-2">טרם טופלו</th>
                        <th scope="col" className="text-right px-3 py-2 w-40">התקדמות</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200">
                      {byAdvisor.map(a => (
                        <Fragment key={a.id}>
                        <tr>
                          <td className="px-3 py-2">{a.id === "__none__" ? (
                            <button type="button" onClick={() => setShowNoAdvisor(v => !v)} aria-expanded={showNoAdvisor}
                              aria-controls="round-no-advisor-details" className="text-red-600 underline decoration-dotted text-right">
                              ללא יועץ בכרטיס <span aria-hidden="true">{showNoAdvisor ? "▲" : "▼"}</span>
                            </button>
                          ) : names[a.id] || "—"}</td>
                          <td className="px-3 py-2">{a.schools}</td>
                          <td className="px-3 py-2">{a.booked}/{a.required}</td>
                          <td className="px-3 py-2 font-semibold">{a.required - a.booked}</td>
                          <td className="px-3 py-2">{a.untouched}</td>
                          <td className="px-3 py-2">
                            <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                              <div className="h-full bg-emerald-500" style={{ width: `${a.required ? (a.booked / a.required) * 100 : 0}%` }} />
                            </div>
                          </td>
                        </tr>
                        {a.id === "__none__" && showNoAdvisor && (
                          <tr id="round-no-advisor-details">
                            <td colSpan={6} className="px-3 py-3 bg-red-50/50">
                              <ul className="flex flex-col gap-2 text-xs text-slate-700">
                                {a.items.map(({ school: s, types }) => (
                                  <li key={s.school_id}>
                                    <a href={`/school/${s.school_id}`} target="_blank" rel="noreferrer" className="font-semibold text-slate-800 hover:underline">{s.school_name}</a>
                                    {" — "}
                                    {types.length
                                      ? <>בכרטיס בית הספר אין {[...new Set(types.flatMap(t => NO_ADVISOR_LISTS[t] || []))].map(l => `יועץ מלווה [${l}]`).join(" ו")} לשנה זו.
                                          {" "}מה עושים: פותחים את כרטיס בית הספר ← "פרטי בית הספר" ← "ליווי", ומוסיפים יועץ.</>
                                      : <>בכרטיס בית הספר אין סוג שירות לשנה זו, ולכן לא ידוע איזו פגישה הוא צריך ועם מי. מה עושים: פותחים את כרטיס בית הספר ← "פרטי בית הספר" ← "ליווי", ובוחרים סוג שירות ויועץ מלווה.</>}
                                    {s.request && (
                                      <span className="block text-slate-500 mt-0.5">
                                        לבית הספר כבר נשלחה בקשה לפגישה — מי שיופיע בה הוא היועץ שהיה בכרטיס בזמן השליחה. אם היועץ הוחלף, יש לבדוק מול בית הספר.
                                      </span>
                                    )}
                                  </li>
                                ))}
                              </ul>
                            </td>
                          </tr>
                        )}
                        </Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
              {(rnd.physical_school_ids || []).length > 0 && (
                <RoundFieldDays readOnly={!canManage} roundId={roundId} exemptIds={rnd.field_exempt_advisor_ids || []} onExemptChange={load} refreshKey={rnd.updated_at}
                  onData={setFieldDays} onError={() => setFieldDays(prev => prev || { failed: true })} />
              )}

              {rnd.plan_mode === "plan" && (
                <RoundCapacitySection readOnly={!canManage} roundId={roundId} onShort={setCapacityShort}
                  onChanged={r => { setNotice(`השינויים בוצעו בסבב.${r.links_updated ? ` ${r.links_updated} בקשות שכבר נשלחו עודכנו.` : ""}${r.dropped ? ` מ־${r.dropped} בתי ספר הוסר הקישור — שלחו להם תזכורת.` : ""}`); load(); onChanged?.(); }} />
              )}
            </div>
          ),
        },
        {
          key: "tasks", title: "משימות",
          tiles: (<>
            <QuadrantTile label="משימות בסבב" value={data.tasks.length} />
            <QuadrantTile label="חסרה פגישה ולא נשלחה בקשה" value={noRequest.length ? noRequest.length : "✓"}
              sub={noRequest.length ? "בתי ספר" : "נשלחו בקשות לכל הפגישות"} tone={noRequest.length ? "text-red-600" : "text-emerald-700"} />
            <QuadrantTile label={`ממתינים ${STALE_REQUEST_DAYS}+ ימים`} value={stale.length} tone={stale.length ? "text-amber-700" : "text-slate-800"} />
          </>),
          body: (
            <div className="flex flex-col gap-4">
              <section aria-labelledby="round-task-card-title" className="bg-white border border-slate-200 rounded-xl p-4 flex flex-col gap-2 text-sm">
                <h4 id="round-task-card-title" className="font-bold text-slate-800">משימת הסבב</h4>
                {toRequest.length === 0 ? (
                  noRequest.length === 0
                    ? <p className="text-emerald-700">✓ נשלחו בקשות לכל הפגישות הנחוצות בסבב.</p>
                    : <p className="text-slate-600">כל בתי הספר שעוד צריכים בקשה כבר במשימה, וממתינים לזמן ביומן של היועץ — ראו "מה עושים עכשיו".</p>
                ) : (
                  <>
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span>
                        <b>{toRequest.length}</b> בתי ספר עדיין צריכים בקשה לקביעת פגישה.
                        {" "}משימה אחת תשלח לכל אחד מהם מייל עם קישור אחד לכל הפגישות שחסרות לו, לפי הגדרות הסבב.
                      </span>
                      <button type="button" onClick={() => showInTable("no_request")} className="text-xs px-3 py-1.5 rounded-lg bg-white border border-slate-300">הצג</button>
                    </div>
                    <span className="flex gap-2 flex-wrap">
                      {remoteNoRequest.length > 0 && (
                        <button type="button" disabled={locked} onClick={() => startTask(remoteNoRequest, { requireAdditional: askAdditional, wholeRound: true })} className={ACTION_BTN}>
                          {physicalNoRequest.length > 0 ? `צור משימה לסבב — מרחוק (${remoteNoRequest.length})` : `צור משימה לסבב (${remoteNoRequest.length})`}
                        </button>
                      )}
                      {physicalNoRequest.length > 0 && (
                        <button type="button" disabled={locked || physicalNoRequestReady.loading || !!physicalNoRequestReady.missing}
                          aria-describedby={physicalNoRequestReady.missing ? "round-norequest-physical-missing" : undefined}
                          onClick={() => startTask(physicalNoRequest, { physical: true, requireAdditional: askAdditional, wholeRound: true })} className={ACTION_BTN}>
                          {physicalNoRequestReady.loading ? "בודק ימי שטח…" : `צור משימה לסבב — פיזית (${physicalNoRequest.length})`}
                        </button>
                      )}
                    </span>
                    {physicalNoRequest.length > 0 && (
                      <p className="text-xs text-slate-500">
                        בסבב הזה פיזי/מרחוק נקבע לבית ספר שלם ולא לכל פגישה, ולכן יש משימה פיזית ומשימה מרחוק.
                      </p>
                    )}
                    {physicalNoRequestReady.missing && (
                      <FieldDaysMissingNote id="round-norequest-physical-missing" names={physicalNoRequestReady.missing} onGo={() => goToFieldDays(physicalNoRequestReady.missingIds)} />
                    )}
                  </>
                )}
              </section>
              {(stale.length > 0 || problems.length > 0 || capacityWaiting.length > 0) && (
                <section aria-labelledby="round-actions-title" className="bg-amber-50/60 border border-amber-200 rounded-xl p-4 flex flex-col gap-2 text-sm">
                  <h4 id="round-actions-title" className="font-bold text-slate-800">מה עושים עכשיו</h4>
                  {stale.length > 0 && (
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span><b>{stale.length}</b> בתי ספר קיבלו בקשה לפני {STALE_REQUEST_DAYS} ימים ויותר ועדיין לא קבעו.</span>
                      <span className="flex gap-2">
                        <button type="button" onClick={() => showInTable("stale")} className="text-xs px-3 py-1.5 rounded-lg bg-white border border-slate-300">הצג</button>
                        <button type="button" disabled={locked} onClick={() => sendReminders(stale)} className={ACTION_BTN}>שלח להם תזכורת</button>
                      </span>
                    </div>
                  )}
                  {capacityWaiting.length > 0 && (
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span>
                        <b>{capacityWaiting.length}</b> בתי ספר עוד לא קיבלו בקשה, כי ליועץ שלהם חסר זמן ביומן. אחרי שמפנים זמן או מאשרים ב"שעות ליועצים", אפשר לשלוח.
                      </span>
                      <span className="flex gap-2">
                        <button type="button" onClick={() => showInTable("problem")} className="text-xs px-3 py-1.5 rounded-lg bg-white border border-slate-300">הצג</button>
                        <button type="button" disabled={locked} onClick={() => sendReminders(capacityWaiting)} className={ACTION_BTN}>שלח להם עכשיו</button>
                      </span>
                    </div>
                  )}
                  {problems.length > 0 && (
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span><b>{problems.length}</b> בתי ספר עם בעיה (חסר איש קשר, סוג שירות, או שליחה שנכשלה).</span>
                      <button type="button" onClick={() => showInTable("problem")} className="text-xs px-3 py-1.5 rounded-lg bg-white border border-slate-300">הצג</button>
                    </div>
                  )}
                </section>
              )}
              <section aria-labelledby="round-tasks-title">
                <h4 id="round-tasks-title" className="font-bold text-slate-800 text-sm mb-2">המשימות בסבב ({data.tasks.length})</h4>
                {tasksWithOtherExclusions.length > 0 && (
                  <div className="mb-2 flex items-center justify-between gap-3 flex-wrap rounded-lg border border-violet-200 bg-violet-50 px-3 py-2 text-sm text-violet-800">
                    <span>
                      {tasksWithOtherExclusions.length === 1 ? "משימה אחת בסבב לא יודעת" : `${tasksWithOtherExclusions.length} משימות בסבב לא יודעות`} על חלק מהיועצים שהסבב מגדיר כ"קובעים לעצמם",
                      ולכן עלולות לבקש מבתי ספר פגישות שהיועץ אמור לקבוע בעצמו.
                    </span>
                    <button type="button" disabled={locked} onClick={() => setSyncExclusionsOpen(true)} className="text-sm px-3 py-1.5 rounded-lg bg-violet-600 text-white hover:bg-violet-700 disabled:opacity-50">עדכן לפי הסבב</button>
                  </div>
                )}
                {data.tasks.length === 0 ? (
                  <p className="text-sm text-slate-500">עוד לא נוצרו משימות. התחילו ב"+ משימה חדשה בסבב".</p>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {data.tasks.map(t => (
                      <li key={t.id}>
                        <button type="button" onClick={() => openTask(t.id)} className="w-full text-right flex items-center justify-between gap-3 border border-slate-200 rounded-lg px-3 py-2 hover:bg-slate-50 text-sm">
                          <span>
                            {t.name}
                            {t.missing_round_exclusions && <span className="mr-2 text-[11px] font-medium bg-violet-100 text-violet-700 rounded-full px-2 py-0.5">חסרים "קובעים לעצמם" של הסבב</span>}
                          </span>
                          <span className="text-xs text-slate-500">
                            {t.cached_total_schools ?? "—"} בתי ספר · {t.cached_actions_completed ?? 0}/{t.cached_actions_needed ?? 0} פגישות · {formatDateDMY((t.created_at || "").slice(0, 10))}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          ),
        },
      ]} />


      {audienceDiff && (
        <ConfirmDialog title="עדכון רשימת בתי הספר" onClose={() => setAudienceDiff(null)} actions={
          <button type="button" disabled={locked || (!audienceDiff.added.length && !audienceDiff.removed.length)} onClick={applyAudience} className="px-4 py-2 rounded-xl bg-blue-600 text-white disabled:opacity-40">עדכן</button>
        }>
          {!audienceDiff.added.length && !audienceDiff.removed.length ? <p>הרשימה מעודכנת — אין שינוי מאז יצירת הסבב.</p> : (
            <>
              {audienceDiff.added.length > 0 && <p><b>{audienceDiff.added.length}</b> בתי ספר עונים היום לסינון ולא בסבב: {audienceDiff.added.slice(0, 10).map(s => s.school_name).join(", ")}{audienceDiff.added.length > 10 ? "…" : ""}</p>}
              {audienceDiff.removed.length > 0 && <p><b>{audienceDiff.removed.length}</b> בתי ספר בסבב כבר לא עונים לסינון: {audienceDiff.removed.slice(0, 10).map(s => s.school_name).join(", ")}{audienceDiff.removed.length > 10 ? "…" : ""}</p>}
            </>
          )}
        </ConfirmDialog>
      )}

      {syncExclusionsOpen && (
        <ConfirmDialog title='עדכון "קובעים לעצמם" לפי הסבב' onClose={() => setSyncExclusionsOpen(false)} actions={
          <button type="button" disabled={locked} onClick={syncTaskExclusions} className="px-4 py-2 rounded-xl bg-blue-600 text-white disabled:opacity-40">עדכן</button>
        }>
          <p>רשימת "קובעים לעצמם" של הסבב תתווסף למשימות הבאות (יועצים שהמשימה כבר מחריגה נשארים):</p>
          <ul className="list-disc pr-5">
            {tasksWithOtherExclusions.map(t => <li key={t.id}>{t.name}</li>)}
          </ul>
          <p>{`לפי הסבב: ${Object.entries(rnd.advisor_exclusions || {}).map(([id, t]) => `${names[id] || "יועץ"} — ${exclusionTypesLabel(t)}`).join(" · ")}.`}</p>
          <p>פגישות של היועצים האלה לא ייספרו יותר כחסרות במשימות, וקישורים שכבר נשלחו לא יציעו יותר לבתי הספר לקבוע אותן. פגישות שכבר נקבעו לא משתנות.</p>
        </ConfirmDialog>
      )}

      {confirmDelete && (
        <ConfirmDialog title="מחיקת הסבב" onClose={() => setConfirmDelete(false)} actions={
          <button type="button" onClick={deleteRound} className="px-4 py-2 rounded-xl bg-red-600 text-white">מחק</button>
        }>
          <p>הסבב יימחק. המשימות שבתוכו יישארו כמשימות רגילות וימשיכו לספור לפי ההגדרות שלהן בלבד, בלי הסבב. בתי ספר שהוצאו מהסבב יוסרו גם מהמשימות. כל הפגישות נשארות כמו שהן.</p>
        </ConfirmDialog>
      )}

      {conflictsModal}
      {coordinatorChoices.length > 0 && (
        <TaskCoordinatorChoiceModal
          key={coordinatorChoices[0].taskId}
          taskId={coordinatorChoices[0].taskId}
          conflicts={coordinatorChoices[0].conflicts}
          onClose={() => setCoordinatorChoices(prev => prev.slice(1))}
          onRetry={ids => sendAfterCoordinatorChoice(coordinatorChoices[0].taskId, ids)}
        />
      )}
      {conflictsOpen && (
        <RoundConflictsModal conflicts={taskConflicts.conflicts} busy={conflictsSaving} error={conflictsError}
          intro="המשימות של הסבב ביקשו את הדברים הבאים, והסבב לא כולל אותם. באישור הם יוסרו מהמשימות."
          saveLabel="לאשר ולהסיר" backLabel="סגירה בלי לשנות" onSave={resolveConflicts} onClose={() => setConflictsOpen(false)} />
      )}

      {editing && (
        <RoundSetupScreen
          round={rnd} guardRef={guardRef} initialStep={editing === "fielddays" ? "fielddays" : null}
          onClose={() => setEditing(false)}
          onCreated={() => { setEditing(false); load(); onChanged?.(); }}
        />
      )}

      {partsSchool && (
        <PartExclusionsModal roundId={roundId} school={partsSchool} names={names} onClose={() => setPartsSchool(null)}
          onSaved={res => { setNotice(partExclusionsSavedNotice(partsSchool.school_name, res)); setPartsSchool(null); load(); }} />
      )}

      {taskDraft && (
        <TaskCreateWizard
          key={taskDraft.key}
          isMeetingTask
          initialAcademicYear={rnd.academic_year}
          roundContext={{ round: rnd, ...taskDraft, taskNames: data.tasks.map(t => (t.name || "").trim()) }}
          // Also on close: "רשימת פגישות" may have raised numbers in the round itself.
          onClose={() => { setTaskDraft(null); load(); }}
          onCreated={() => { setTaskDraft(null); load(); onChanged?.(); }}
        />
      )}
    </div>
  );
}
