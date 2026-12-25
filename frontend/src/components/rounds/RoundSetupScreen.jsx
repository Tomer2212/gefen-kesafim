import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import ConditionGroupsEditor, { GEFEN_CURRENT_SPLIT_OPTIONS } from "../tasks/ConditionGroupsEditor";
import GefenCurrentCustomizeModal from "../tasks/GefenCurrentCustomizeModal";
import DirectStyleDateInput from "../tasks/DirectStyleDateInput";
import { AcademicYearSelector } from "../AcademicYearSelector";
import { STAGE_SCOPE_OPTIONS } from "../tasks/taskShared";
import { DEFAULT_ACADEMIC_YEAR } from "../../constants/academicYears";
import PhysicalVisitorsModal from "./PhysicalVisitorsModal";
import RoundPhysicalTable, { visitorChoice, visitorIds } from "./RoundPhysicalTable";
import StageScopeCustomizeModal from "../tasks/StageScopeCustomizeModal";
import AdvisorExclusionsEditor from "../tasks/AdvisorExclusionsEditor";
import AdvisorChoiceList, { choiceKey, openChoiceItems, withChoice } from "../tasks/AdvisorChoiceList";
import { useRoundSave } from "./RoundConflictsModal";
import MeetingRulesEditor, { RulesIntro } from "../meetingPlan/MeetingRulesEditor";
import { EMPTY_RULE, cleanRule, firstMissing, isRuleComplete, ruleSummary } from "../../constants/meetingRules";
import RoundPlanStep, { missingParts, partAnswer, partFieldDayHours, partFieldDayOffer, partFieldDayOfferHours, partFieldDays, partMonths, partPhysical, partPhysicalCounts, partTotal, physicalPatch, planPayload, physicalMeetings, isSettled, rowMeetings, sameParts, schoolZone, withPatch } from "./RoundPlanStep";
import FieldDaysStep from "./FieldDaysStep";
import CapacityStep from "./CapacityStep";
import RoundBlockedHoursStep, { CalendarSection } from "./RoundBlockedHoursStep";
import { WeekSummary } from "../workHours/WorkHoursPanel";
import RoundAudienceStep from "./RoundAudienceStep";
import { formatDateDMY } from "../tasks/taskShared";
import { PLAN_PART_LABELS } from "./roundsShared";

// "סבב פגישות חדש" / "עריכת הסבב" — a full screen of short steps: name and dates, which schools
// (RoundAudienceStep), what each needs, how many (only "לפי תוכנית העבודה" — RoundPlanStep), in person
// or not, and a summary. A new round can be kept as a draft (routers/round_setup_router.py) — saved
// only when asked. Everything else (wording, channel, advisor calendar rules) is decided per task
// inside the round. See backend/routers/rounds_router.py.
// "אפיון הפגישות": each question in a box of its own.
const NEED_BOX = "rounded-2xl border border-black p-4 flex flex-col gap-2";
const STEP_LABELS = { name: "הגדרות הסבב", schools: "בתי ספר", need: "אפיון הפגישות", advisors: "יועצים", plan: "כמה פגישות לכל בית ספר", constraints: "פיזי או מרחוק", fielddays: "ימי שטח", capacity: "היצע מול ביקוש", summary: "סיכום" };
const DEFAULT_CONDITIONS = [
  { type: "field", field: "client_status", op: "eq", value: "active" },
];
const TYPE_PILLS = [
  { value: "by_service", label: "לפי סוג שירות בכרטיס בית ספר" },
  { value: "gefen", label: "גפן" }, { value: "current", label: "שוטף" }, { value: "gefen_current", label: "גפן+שוטף" },
  { value: "district", label: "מחוז" }, { value: "takuma", label: "תקומה" },
];
const COUNT_OPTIONS = [1, 2, 3, 4, 5];
const EMPTY_PHYSICAL_GROUPS = [{ conditions: [{ type: "field", field: "", op: "eq", value: "" }] }];

// JSON with every object's keys sorted, at any depth — the same content always gives the same string.
export function stableStringify(value) {
  const sort = v => (Array.isArray(v) ? v.map(sort)
    : v && typeof v === "object" ? Object.fromEntries(Object.keys(v).sort().map(k => [k, sort(v[k])])) : v);
  return JSON.stringify(sort(value));
}
// A draft's saved planInputs string (older drafts wrote it with a plain JSON.stringify).
function stableInputs(s) {
  try { return stableStringify(JSON.parse(s)); } catch { return s; }
}
// Two planInputs differing only in the school list (index 7) or the גפן+שוטף choices (11, 12 —
// missing in drafts saved before them): the answers are per school and part, still valid.
function onlySchoolsChanged(a, b) {
  try {
    const [x, y] = [JSON.parse(a), JSON.parse(b)];
    for (const i of [7, 11, 12, 13]) x[i] = y[i] = null;
    return stableStringify(x) === stableStringify(y);
  } catch { return false; }
}

// The physical-schools filter's conditions that can already be evaluated: a field condition
// counts once a field and a value were chosen. Empty groups are dropped; [] = no active filter.
function readyGroups(groups) {
  const ready = c => c.type !== "field" || (c.field && c.value !== "" && c.value != null && !(Array.isArray(c.value) && !c.value.length));
  return groups.map(g => ({ ...g, conditions: g.conditions.filter(ready) })).filter(g => g.conditions.length);
}

function pill(active) {
  return `text-sm px-4 py-1.5 rounded-lg border transition-colors ${active ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black text-black hover:bg-slate-50"}`;
}

function ScreenDialog({ title, children, actions, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-dialog-title"
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }} className="bg-white rounded-2xl shadow-2xl w-full max-w-lg p-6 flex flex-col gap-4 text-sm">
        <h2 id="round-dialog-title" className="text-lg font-bold text-slate-800">{title}</h2>
        {children}
        <div className="flex flex-wrap gap-2 justify-end">{actions}</div>
      </div>
    </div>
  );
}
const ghostBtn = "px-4 py-2 rounded-xl border border-slate-300 text-slate-700 bg-white hover:bg-slate-50";

// round (optional) = "עריכת הסבב": the same steps, filled from the round; saving PATCHes it. The
// school list is rebuilt only when the filter or selection was changed.
// draft (optional) = a saved draft to go on with. guardRef = AdminPage's leave-page question.
// initialStep: a step key to open at (the round dashboard's "עריכת ימי השטח" → "fielddays").
export default function RoundSetupScreen({ initialAcademicYear, onClose, onCreated, round = null, draft = null, onOpenDraft, guardRef = null,
  initialStep = null }) {
  const { ref, handleKeyDown } = useFocusTrap(() => requestClose());
  const saved = draft?.payload || {};
  const req0 = round?.requirement || saved.requirement || {};
  const [step, setStep] = useState(() => (saved.step && !saved.stepsV && saved.step >= 3 ? saved.step - 1 : saved.step || 1));
  const [attempted, setAttempted] = useState(false);
  const [name, setName] = useState(round?.name || saved.name || "");
  const [academicYear, setAcademicYear] = useState(round?.academic_year || saved.academicYear || initialAcademicYear || DEFAULT_ACADEMIC_YEAR);
  const [startDate, setStartDate] = useState(round?.start_date || saved.startDate || "");
  const [endDate, setEndDate] = useState(round?.end_date || saved.endDate || "");
  const initialAudienceMode = round && !round.criteria ? "manual" : saved.audienceMode || "filter";
  const initialGroups = round?.criteria?.groups?.length ? round.criteria.groups : saved.groups || [{ conditions: DEFAULT_CONDITIONS.map(c => ({ ...c })) }];
  const initialManualIds = round && !round.criteria ? round.school_ids || [] : saved.manualIds || [];
  // In the round although they don't answer its filter (added by hand, or put back).
  const initialManualAddIds = round?.criteria
    ? Object.entries(round.auto_removed || {}).filter(([, e]) => e.state === "kept").map(([sid]) => sid)
    : saved.manualAddIds || [];
  const [audienceMode, setAudienceMode] = useState(initialAudienceMode);
  const [groups, setGroups] = useState(initialGroups);
  const [manualIds, setManualIds] = useState(initialManualIds);
  const [manualAddIds, setManualAddIds] = useState(initialManualAddIds);
  const [fieldOptions, setFieldOptions] = useState([]);
  const [allSchools, setAllSchools] = useState([]);
  const [audience, setAudience] = useState([]); // every active school: {matches, reasons, ...}
  const [audienceLoading, setAudienceLoading] = useState(true);
  const [audienceError, setAudienceError] = useState(false);
  const [audienceRetry, setAudienceRetry] = useState(0);
  const [type, setType] = useState(req0.meeting_service_type || "by_service");
  const [split, setSplit] = useState(req0.gefen_current_split || null);
  const [count, setCount] = useState(req0.count_per_school || 1);
  // "plan" = each school's number from its card plan; "fixed" = the same count for everyone.
  // An existing round keeps its mode (null for a new round until chosen).
  const [planMode, setPlanMode] = useState(round ? (round.plan_mode === "plan" ? "plan" : "fixed") : saved.planMode || null);
  const [planRows, setPlanRows] = useState([]);
  const [planOverlaps, setPlanOverlaps] = useState([]);
  const [planMonths, setPlanMonths] = useState([]); // the round's months: [{month, start, end}]
  const [planLoading, setPlanLoading] = useState(planMode === "plan");
  const [planLoadedFor, setPlanLoadedFor] = useState(null); // the planInputs the rows on screen were loaded for
  const [planError, setPlanError] = useState("");
  const [planAnswers, setPlanAnswers] = useState(saved.planAnswers || {});
  // {school_id: reason} — schools moved by hand to "דורשים התייחסות" (kept in the draft).
  const [planFlags, setPlanFlags] = useState(saved.planFlags || {});
  // Schools with no meeting in the round confirmed as needing none ({school_id: bool}, RoundPlanStep).
  const [zeroOk, setZeroOk] = useState(saved.zeroOk || {});
  // Editing a round: its schools with no meeting were confirmed when it was created.
  const zeroDefault = useMemo(() => new Set(round?.school_ids || []), [round]);
  const [planTodoCount, setPlanTodoCount] = useState(0);
  // What counts as a meeting in this round: a new one follows the org's rule unless changed here
  // (customRule); an org with no rule yet sets one now. A round from before the rules has none.
  const [orgRule, setOrgRule] = useState(round ? null : undefined); // undefined = loading, false = failed
  const [canSaveOrgRule, setCanSaveOrgRule] = useState(false);
  const [customRule, setCustomRule] = useState(round?.meeting_rules?.rule || saved.customRule || null);
  const [ruleOverride, setRuleOverride] = useState(!!(round?.meeting_rules?.override || saved.ruleOverride));
  const [saveOrgRule, setSaveOrgRule] = useState(saved.saveOrgRule ?? true);
  // "רק לפי תוכנית העבודה" (2026-12-09): the round asks exactly the work plan's meetings for its dates —
  // no rule, nothing from before it, no questions (meeting_rules {plan_only}). A new round starts with
  // it; a draft saved before the choice existed keeps what it had (its own answers / the org's rule).
  const [planOnly, setPlanOnly] = useState(round ? !!round.meeting_rules?.plan_only : saved.planOnly ?? !Object.keys(saved).length);
  const roundPlanOnly = !!round?.meeting_rules?.plan_only;
  const [decisions, setDecisions] = useState(saved.decisions || {}); // {meeting_id: bool} — unclear meetings
  const [excludedIds, setExcludedIds] = useState(() => new Set(round?.excluded_school_ids || saved.excludedIds || []));
  // In-person months in the plans pre-mark schools in "אילוצים" — once, for a new round only.
  const physicalPrefilledRef = useRef(!!saved.physicalPrefilled);
  // A round by the work plan marks each meeting as in person in its table (🏫), and then sets the
  // advisors' field days; a fixed-count round marks whole schools ("פיזי או מרחוק").
  const stepKeys = ["name", "schools", "need", "advisors", ...(planMode === "plan" ? ["plan", "fielddays", "capacity"] : ["constraints"]), "summary"];
  const stepKey = stepKeys[Math.min(step, stepKeys.length) - 1];
  const [stageScope, setStageScope] = useState(req0.stage_scope || null);
  const [scopeBySchool, setScopeBySchool] = useState(req0.stage_scope_by_school || {});
  const [customizing, setCustomizing] = useState(false);
  // גפן+שוטף: the default for schools with the same advisor for both (an existing round without it =
  // one combined meeting, as before), and per-school exceptions for any גפן+שוטף school.
  const [sameSplit, setSameSplit] = useState(req0.gefen_current_same_split || (round ? "combined" : null));
  const [gcBySchool, setGcBySchool] = useState(req0.gefen_current_split_by_school || {});
  const [gcCustomizing, setGcCustomizing] = useState(null); // "diff" | "same"
  const [hasPhysical, setHasPhysical] = useState(round ? (round.physical_school_ids || []).length > 0 : saved.hasPhysical ?? null);
  const [physicalIds, setPhysicalIds] = useState(round?.physical_school_ids || saved.physicalIds || []);
  const [physicalQuery, setPhysicalQuery] = useState("");
  // {school_id: [advisor_id]} — who goes out to a physical גפן+שוטף school with two different advisors.
  const [physicalVisitors, setPhysicalVisitors] = useState(round?.physical_visitors || saved.physicalVisitors || {});
  // POST /rounds/physical-preview for the "פיזי או מרחוק" step (null = loading / failed).
  const [physPreview, setPhysPreview] = useState(null);
  const [physPreviewError, setPhysPreviewError] = useState(false);
  const [physPreviewRetry, setPhysPreviewRetry] = useState(0);
  // "סימון לפי סינון": the same field filter as step 2, run on the round's schools only.
  const [filterOpen, setFilterOpen] = useState(false);
  const [physicalGroups, setPhysicalGroups] = useState(EMPTY_PHYSICAL_GROUPS);
  const [physicalMatchIds, setPhysicalMatchIds] = useState(null); // null = no active filter
  const [physicalMatchLoading, setPhysicalMatchLoading] = useState(false);
  const [showOnlySelected, setShowOnlySelected] = useState(false);
  const [physicalMatchError, setPhysicalMatchError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [decideError, setDecideError] = useState("");
  const [draftRow, setDraftRow] = useState(draft ? { id: draft.id, updated_at: draft.updated_at } : null);
  const [draftNotice, setDraftNotice] = useState("");
  const [draftError, setDraftError] = useState("");
  const [draftConflict, setDraftConflict] = useState(null); // someone else saved this draft meanwhile
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState("");
  // "יועצים שקובעים לעצמם" — a new round starts from the org's default list (undefined until it loads).
  const [exclusions, setExclusions] = useState(round ? (round.advisor_exclusions || {}) : saved.exclusions);
  const [orgUsers, setOrgUsers] = useState([]);
  // "הוסף בכל זאת" — {school_id: {part: {advisor_ids, length}}}: a type the card doesn't have, this round only.
  const [partAdditions, setPartAdditions] = useState(() => (round ? round.part_additions : saved.partAdditions) || {});
  // "יותר מיועץ מלווה אחד מאותו סוג": the answers given in the "יועצים" step ("sid|key" → ids —
  // AdvisorChoiceList) and the questions (POST /rounds/advisor-choice-preview; null = loading).
  const [advisorPicks, setAdvisorPicks] = useState(() => saved.advisorPicks || {});
  const [advisorQuestions, setAdvisorQuestions] = useState(null);
  const [advisorQuestionsError, setAdvisorQuestionsError] = useState(false);
  const [myRole, setMyRole] = useState(null);

  useEffect(() => {
    axios.get("/tasks/field-options").then(r => setFieldOptions(r.data?.fields || [])).catch(() => {});
    axios.get("/schools/", { params: { scope: "admin" } }).then(r => setAllSchools(r.data || [])).catch(() => {});
    axios.get("/schools/users/all").then(r => setOrgUsers(r.data || [])).catch(() => {});
    axios.get("/schools/users/me").then(r => setMyRole(r.data?.role || null)).catch(() => {});
    if (!round) {
      axios.get("/rounds/meeting-rules")
        .then(r => {
          setOrgRule(r.data?.rule || null);
          setCanSaveOrgRule(!!r.data?.can_edit);
        })
        .catch(() => setOrgRule(false));
    }
  }, []);

  const criteria = { groups: audienceMode === "filter" ? groups : [] };
  // Every school with whether it answers the filter and why not. The lists stay on screen while a
  // changed filter is checked.
  useEffect(() => {
    let stale = false;
    setAudienceLoading(true);
    setAudienceError(false);
    const timer = setTimeout(() => {
      axios.post("/rounds/audience-explain", { academic_year: academicYear, criteria })
        .then(r => { if (!stale) { setAudience(r.data?.schools || []); setAudienceLoading(false); } })
        .catch(() => { if (!stale) { setAudienceError(true); setAudienceLoading(false); } });
    }, 400);
    return () => { stale = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [academicYear, audienceMode, JSON.stringify(criteria), audienceRetry]);

  // The round's schools: by the filter + added by hand, minus the ones taken out. (candidates also
  // holds the taken-out ones — the plan table shows them dimmed.)
  // A round being edited keeps its own list until the filter or the list itself is changed.
  const audienceChanged = !!round && (audienceMode !== initialAudienceMode
    || JSON.stringify(audienceMode === "filter" ? [groups, manualAddIds] : manualIds)
      !== JSON.stringify(audienceMode === "filter" ? [initialGroups, initialManualAddIds] : initialManualIds));
  const candidates = useMemo(() => {
    if (round && !audienceChanged) {
      const members = new Set(round.school_ids || []);
      return audience.filter(s => members.has(s.school_id));
    }
    const ids = new Set(audienceMode === "manual" ? manualIds : manualAddIds);
    return audience.filter(s => ids.has(s.school_id) || (audienceMode === "filter" && s.matches));
  }, [audience, audienceMode, manualIds, manualAddIds, round, audienceChanged]);
  const previewSchools = useMemo(() => candidates.filter(s => !excludedIds.has(s.school_id)), [candidates, excludedIds]);
  const sixYearSchools = useMemo(() => previewSchools.filter(s => s.stage === "sheshshnati"), [previewSchools]);
  const hasSixYear = sixYearSchools.length > 0;
  // Choices of schools that left the list stay in case they return, but are never counted or sent.
  const customScopes = Object.fromEntries(sixYearSchools
    .filter(s => scopeBySchool[s.school_id] && scopeBySchool[s.school_id] !== stageScope).map(s => [s.school_id, scopeBySchool[s.school_id]]));
  const customCount = Object.keys(customScopes).length;
  // גפן+שוטף schools of the round: different advisors for גפן and שוטף, or the same ones.
  const gcSchools = useMemo(() => previewSchools.filter(s => s.service_type === "gefen_current"), [previewSchools]);
  const gcDiffSchools = useMemo(() => gcSchools.filter(s => !s.gc_same), [gcSchools]);
  const gcSameSchools = useMemo(() => gcSchools.filter(s => s.gc_same), [gcSchools]);
  const gcDefault = s => (s.gc_same ? (s.gc_separate_card ? "separate" : sameSplit) : split);
  // Exceptions of the schools still in the round that differ from their default.
  const customGc = Object.fromEntries(gcSchools
    .filter(s => gcBySchool[s.school_id] && gcBySchool[s.school_id] !== gcDefault(s)).map(s => [s.school_id, gcBySchool[s.school_id]]));
  const gcCustomCount = group => (group === "same" ? gcSameSchools : gcDiffSchools).filter(s => customGc[s.school_id]).length;
  const gcCoordinatorsDiffer = gcSameSchools.filter(s => s.gc_coordinators?.differ).length;
  const activePhysicalGroups = readyGroups(physicalGroups);
  useEffect(() => {
    setPhysicalMatchError(false);
    if (!activePhysicalGroups.length) { setPhysicalMatchIds(null); setPhysicalMatchLoading(false); return; }
    let stale = false;
    setPhysicalMatchLoading(true);
    const timer = setTimeout(() => {
      axios.post("/tasks/preview", { criteria: { groups: activePhysicalGroups }, academic_year: academicYear })
        .then(r => { if (!stale) setPhysicalMatchIds(new Set((r.data?.schools || []).map(s => s.school_id))); })
        // A failed check must not read as "0 schools match" — show it, and offer no bulk action.
        .catch(() => { if (!stale) { setPhysicalMatchIds(null); setPhysicalMatchError(true); } })
        .finally(() => { if (!stale) setPhysicalMatchLoading(false); });
    }, 400);
    return () => { stale = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [academicYear, JSON.stringify(activePhysicalGroups)]);

  // Only schools the round asks a meeting of can be physical: not one whose advisors all book their
  // own meetings (physical-preview: no parts), nor — in a round by plan — one with no meeting in it.
  // Until the preview loads (or if it fails) every school of the round is listed.
  const planById = useMemo(() => new Map(planRows.map(r => [r.school_id, r])), [planRows]);
  const physicalSchools = useMemo(() => previewSchools.filter(s => {
    if (physPreview && !(physPreview.schools.get(s.school_id) || []).length) return false;
    const row = planMode === "plan" ? planById.get(s.school_id) : null;
    return !row || Object.keys(row.parts).some(part => (partTotal(row, part, planAnswers) || 0) > 0);
  }), [previewSchools, physPreview, planMode, planById, planAnswers]);
  // The round's schools that match the filter (the preview itself runs on the whole org).
  const physicalMatches = useMemo(
    () => physicalMatchIds ? physicalSchools.filter(s => physicalMatchIds.has(s.school_id)) : null,
    [physicalSchools, physicalMatchIds],
  );
  const physicalIdSet = useMemo(() => new Set(physicalIds), [physicalIds]);
  // Marks outside the round (its school list changed in step 2) are kept in case the school comes
  // back, but they are never counted, validated or sent — the server would drop them anyway.
  const physicalIdsInRound = physicalSchools.filter(s => physicalIdSet.has(s.school_id)).map(s => s.school_id);
  // Marked schools that must still say who goes out to them.
  const visitorsMissing = physPreview
    ? physicalIdsInRound.filter(sid => physPreview.conflicts.has(sid) && !visitorChoice(physPreview.conflicts.get(sid), physicalVisitors[sid]))
    : [];
  const physicalMatchSelected = physicalMatches ? physicalMatches.filter(s => physicalIdSet.has(s.school_id)).length : 0;
  const physicalCandidates = useMemo(() => {
    const q = physicalQuery.trim();
    let list = physicalMatches || physicalSchools;
    if (showOnlySelected) list = list.filter(s => physicalIdSet.has(s.school_id));
    return q ? list.filter(s => `${s.school_name} ${s.symbol || ""} ${s.city || ""} ${s.authority || ""}`.includes(q)) : list;
  }, [physicalSchools, physicalMatches, physicalQuery, showOnlySelected, physicalIdSet]);

  const planActiveRows = planRows.filter(r => !excludedIds.has(r.school_id));
  // "ימי שטח": the in-person meetings of the table, and whether each month has a field day (FieldDaysStep).
  const fieldMeetings = useMemo(() => physicalMeetings(planRows, planAnswers, excludedIds), [planRows, planAnswers, excludedIds]);
  const [fieldDaysStatus, setFieldDaysStatus] = useState({ ok: false, loading: true });
  // "היצע מול ביקוש": its result, the shortages the manager accepted ("ידוע לי", kept in the draft),
  // and the field day's hours from the previous step.
  const [capacityStatus, setCapacityStatus] = useState({ ok: false, loading: true });
  const [capacityAcks, setCapacityAcks] = useState(saved.capacityAcks || {});
  // "תאריכים חסומים ושעות עבודה": checked by the manager (kept in the draft), and what it showed.
  const [workConfirm, setWorkConfirm] = useState(!!saved.workConfirm);
  const [blockInfo, setBlockInfo] = useState({});
  // The summary: how many of the round's schools each blocked date blocks (known only once the schools are chosen).
  const [summaryBlocked, setSummaryBlocked] = useState(null);
  const [hoursDirty, setHoursDirty] = useState(false);
  // "יומני היועצים": {answer: "yes"|"unsure", taskId, taskCount} — the optional "סמן כבוצע" task.
  const [calendar, setCalendar] = useState(saved.calendar || {});
  // The round's schools' accompanying advisors (from their cards) — who the calendar task can go to.
  const roundAdvisors = useMemo(() => {
    const ids = new Set(previewSchools.map(x => x.school_id));
    const map = new Map();
    for (const sc of allSchools) {
      if (!ids.has(sc.id)) continue;
      for (const p of [...(sc.advisors_gefen || []), ...(sc.advisors_current || []), ...(sc.advisors_district || [])]) {
        // A manager can't send a person task to the owner (person_tasks_router._can_assign_task_to).
        const role = orgUsers.find(u => u.id === p?.id)?.role;
        if (p?.id && !map.has(p.id)) map.set(p.id, { id: p.id, name: p.full_name || p.email || "יועץ", cantAssign: myRole !== "owner" && role === "owner" });
      }
    }
    return [...map.values()].sort((a, b) => a.name.localeCompare(b.name, "he"));
  }, [allSchools, previewSchools, orgUsers, myRole]);
  // "יותר מיועץ מלווה אחד מאותו סוג" — asked in the "יועצים" step for the round's schools, before
  // field days and capacity are worked out (they then count only the chosen advisors). Answered by
  // the step, the round's stored answers, or the filter naming an advisor (from_filter).
  const advisorQuestionInputs = stableStringify([academicYear, startDate, endDate, type, split, stageScope, customScopes, sameSplit, customGc,
    previewSchools.map(s => s.school_id).sort(), exclusions, partAdditions, audienceMode, criteria]);
  // Loaded from the "יועצים" step on (not only there): saving needs the step valid, and an edited
  // round / a draft may be saved or reopened at any later step.
  const advisorsStepReached = stepKeys.indexOf(stepKey) >= stepKeys.indexOf("advisors");
  useEffect(() => {
    if (!advisorsStepReached || audienceLoading || audienceError || exclusions === undefined) return;
    if (!previewSchools.length || !type || !startDate || !endDate) { setAdvisorQuestions([]); return; }
    let stale = false;
    setAdvisorQuestions(null);
    setAdvisorQuestionsError(false);
    axios.post("/rounds/advisor-choice-preview", {
      academic_year: academicYear, start_date: startDate, end_date: endDate, school_ids: previewSchools.map(s => s.school_id),
      requirement: requirementPayload(), advisor_exclusions: exclusions || {}, part_additions: partAdditions,
      criteria: audienceMode === "filter" ? criteria : null, manual_school_ids: audienceMode === "manual" ? manualIds : null,
      round_id: round?.id || null,
    })
      .then(r => { if (!stale) setAdvisorQuestions(r.data?.schools || []); })
      .catch(() => { if (!stale) setAdvisorQuestionsError(true); });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [advisorsStepReached, advisorQuestionInputs, audienceLoading, audienceError]);
  const advisorChoiceItems = useMemo(() => (advisorQuestions || []).flatMap(s => s.advisor_choice.map(q => ({
    schoolId: s.school_id, schoolName: s.school_name, q,
  }))), [advisorQuestions]);
  const openAdvisorChoices = openChoiceItems(advisorChoiceItems, advisorPicks);
  // {school_id: {key: [advisor ids]}} — every answered question (here, stored or by the filter).
  const advisorChoices = useMemo(() => {
    const out = {};
    for (const it of advisorChoiceItems) {
      const ids = advisorPicks[choiceKey(it.schoolId, it.q.key)]?.length ? advisorPicks[choiceKey(it.schoolId, it.q.key)] : it.q.chosen;
      if (ids?.length) out[it.schoolId] = { ...out[it.schoolId], [it.q.key]: ids };
    }
    return out;
  }, [advisorChoiceItems, advisorPicks]);
  const [fieldHoursPerDay, setFieldHoursPerDay] = useState(6);
  // "ימי שטח" board: the days one meeting ("sid|part|MM") may be booked on.
  // One meeting's field days for its month, from the "ימי שטח" board: change = {days (what the
  // school may book), offer (the dates its row offers it), hours / offerHours ({date: [from, to]})}
  // — each optional; what's missing stays as it is.
  // A combined גפן+שוטף meeting ("gefen_current" on the board, or one of its parts) — both parts.
  function assignFieldDays(key, change) {
    const [sid, part, month] = key.split("|");
    setPlanAnswers(prev => {
      const row = planRows.find(r => r.school_id === sid);
      if (!row) return prev;
      const lead = sameParts(row, part)[0];
      if (!row.parts?.[lead]) return prev;
      const patch = {};
      if (change.days) patch.field_days = { ...partFieldDays(row, lead, prev), [month]: change.days };
      if (change.offer) patch.field_day_offer = { ...partFieldDayOffer(row, lead, prev), [month]: change.offer };
      if (change.hours) patch.field_day_hours = { ...partFieldDayHours(row, lead, prev), [month]: change.hours };
      if (change.offerHours) patch.field_day_offer_hours = { ...partFieldDayOfferHours(row, lead, prev), [month]: change.offerHours };
      return withPatch(prev, row, lead, patch);
    });
  }
  // "הצעות לחיסכון בנסיעות" → "להקדים": one meeting of `from` moves to `to`, in person, on that field day.
  // Like any change in the table, it is saved with the round.
  // A combined meeting ("gefen_current") moves in both of its parts; a part's own extra one in that part.
  function moveMeeting(sid, part, from, to, day) {
    setPlanAnswers(prev => {
      const row = planRows.find(r => r.school_id === sid);
      const movers = part === "gefen_current" ? ["gefen", "current"] : [part];
      if (!row || movers.some(p => !row.parts?.[p])) return prev;
      const lead = sameParts(row, movers[0])[0];
      let next = prev;
      for (const p of movers) {
        const months = { ...(partMonths(row, p, prev) || {}) };
        if (!(Number(months[from]) > 0)) return prev;
        months[from] = Number(months[from]) - 1;
        months[to] = Number(months[to] || 0) + 1;
        if (!months[from]) delete months[from];
        next = { ...next, [sid]: { ...(next[sid] || {}), [p]: { ...(next[sid]?.[p] || {}), months, planned_in: undefined } } };
      }
      // The moved meeting was one of `from`'s in-person ones: one less there, one more in `to`.
      const counts = partPhysicalCounts(row, lead, prev);
      const leftInFrom = Math.max(...sameParts(row, lead).map(p => Number(partMonths(row, p, next)?.[from] || 0)));
      const fromLeft = Math.min((counts[from] || 0) - 1, leftInFrom);
      const physical = [...new Set([...partPhysical(row, lead, prev).filter(m => m !== from || fromLeft > 0), to])];
      const add = (map, m) => ({ ...map, [m]: [...new Set([...(map[m] || []), day])].sort() });
      const days = add(partFieldDays(row, lead, prev), to);
      const offer = add(partFieldDayOffer(row, lead, prev), to);
      const marks = physicalPatch(row, lead, next, physical, { [from]: fromLeft, [to]: (counts[to] || 0) + 1 });
      return withPatch(next, row, lead, { ...marks, field_days: days, field_day_offer: offer });
    });
  }
  function makeRemote(schools, month) {
    setPlanAnswers(prev => {
      let next = prev;
      for (const { school_id: sid, parts } of schools) {
        const row = planRows.find(r => r.school_id === sid);
        if (!row) continue;
        for (const part of parts) {
          const lead = sameParts(row, part)[0];  // a combined meeting: both of its parts
          if (!row.parts?.[lead]) continue;
          const physical = partPhysical(row, lead, next).filter(m => m !== month);
          next = withPatch(next, row, lead, physicalPatch(row, lead, next, physical));
        }
      }
      return next;
    });
  }
  useEffect(() => {
    if (stepKey !== "summary" || !startDate || !endDate) return;
    let stale = false;
    axios.post("/rounds/blocked-dates-preview", { start_date: startDate, end_date: endDate, school_ids: previewSchools.map(x => x.school_id) })
      .then(r => { if (!stale) setSummaryBlocked(r.data.rules || []); })
      .catch(() => { if (!stale) setSummaryBlocked(null); });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stepKey, startDate, endDate, previewSchools.length]);
  const stepValid = {
    name: name.trim() && startDate && endDate && startDate <= endDate && !hoursDirty && (round || workConfirm),
    schools: !audienceLoading && !audienceError && previewSchools.length > 0,
    need: type && (type !== "by_service" || (split && (!gcSameSchools.length || sameSplit))) && (!hasSixYear || type === "current" || stageScope) && planMode
      && (planOnly || (customRule ? isRuleComplete(customRule) : (round && !roundPlanOnly) || orgRule)),
    advisors: exclusions !== undefined && (round || !!calendar.answer) && advisorQuestions !== null && !openAdvisorChoices.length,
    // "דורשים התייחסות" must be empty (RoundPlanStep reports it; the number check stays for safety).
    plan: !planLoading && !planError && planActiveRows.length > 0 && planActiveRows.every(r => !missingParts(r, planAnswers).length)
      && planActiveRows.every(r => isSettled(schoolZone(r, planAnswers, excludedIds, planFlags, { zeroOk, zeroDefault, months: planMonths.map(x => x.month) })))
      && planTodoCount === 0,
    constraints: hasPhysical === false || (hasPhysical === true && physicalIdsInRound.length > 0 && !visitorsMissing.length),
    fielddays: fieldDaysStatus.ok,
    capacity: capacityStatus.ok,
    summary: true,
  };
  // A step can be opened from the top bar once everything before it is filled in. Editing a round
  // that exists, any step but the summary opens straight away (its earlier steps were filled when it
  // was created); saving still needs every step valid (allValid).
  const allValid = stepKeys.slice(0, -1).every(k => stepValid[k]);
  const canOpen = i => (round && i < stepKeys.length - 1) || stepKeys.slice(0, i).every(k => stepValid[k]);
  const openedInitial = useRef(false);
  useEffect(() => {
    if (openedInitial.current || !initialStep) return;
    const i = stepKeys.indexOf(initialStep);
    if (i >= 0) { openedInitial.current = true; setStep(i + 1); }
  }, [initialStep, stepKeys.join()]); // eslint-disable-line react-hooks/exhaustive-deps
  function goTo(key) {
    const i = stepKeys.indexOf(key);
    if (i >= 0 && canOpen(i)) { setAttempted(false); setStep(i + 1); }
  }

  function next() {
    if (!stepValid[stepKey]) {
      setAttempted(true);
      return;
    }
    setAttempted(false);
    setStep(step + 1);
  }

  // The "כמה פגישות לכל בית ספר" table — loaded from that step on, whenever what it depends on changes.
  // Numbers typed in for other dates / schools / type no longer fit, so they are dropped then.
  // Compared by content, never by key order: a draft's objects (exclusions, the rule) come back from
  // Postgres (JSONB) with their keys reordered — a plain JSON.stringify read that as "the round
  // changed" and wiped every answer on opening a draft (2026-12-09).
  const planInputsRef = useRef(saved.planInputs ? stableInputs(saved.planInputs) : null);
  const [planReload, setPlanReload] = useState(0);
  const candidateIds = candidates.map(s => s.school_id);
  // The last two (גפן+שוטף combined or separate, per school) change which schools have ONE combined
  // meeting — the table is loaded again, but they keep their answers (onlySchoolsChanged).
  const planInputs = stableStringify([academicYear, startDate, endDate, type, split, stageScope, customScopes, [...candidateIds].sort(),
    exclusions, customRule, ruleOverride, sameSplit, customGc, planOnly]);
  const planNeeded = planMode === "plan" && ["plan", "fielddays", "capacity", "summary"].includes(stepKey);
  function planBody(extra) {
    return {
      academic_year: academicYear, start_date: startDate, end_date: endDate, manual_school_ids: candidateIds,
      requirement: requirementPayload(), advisor_exclusions: exclusions || {}, round_id: round?.id || null,
      meeting_rules: rulesPayload(), counted_meetings: decisions, part_additions: partAdditions, ...extra,
    };
  }
  useEffect(() => {
    if (!planNeeded || audienceLoading || audienceError) return;
    if (planInputsRef.current !== planInputs) {
      // Answers are kept per school: a school joining or leaving the list (a draft reopened days
      // later, after someone edited a school's details) leaves the other schools' answers as they are.
      if (planInputsRef.current !== null && !onlySchoolsChanged(planInputsRef.current, planInputs)) { setPlanAnswers({}); setDecisions({}); }
      planInputsRef.current = planInputs;
    }
    let stale = false;
    setPlanRows([]); // rows of other dates / schools / rule must not stay on screen while loading
    setPlanLoading(true);
    setPlanError("");
    axios.post("/rounds/plan-preview", planBody({}))
      .then(r => { if (!stale) { setPlanRows(r.data?.schools || []); setPlanOverlaps(r.data?.overlaps || []); setPlanMonths(r.data?.months || []); setPlanLoading(false); setPlanLoadedFor(planInputs); } })
      .catch(() => { if (!stale) { setPlanError("טעינת תוכניות העבודה נכשלה."); setPlanLoading(false); } });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planNeeded, planInputs, audienceLoading, audienceError, planReload]);
  // The table's meetings are known only once its rows came back for what's on screen now. Until
  // then "ימי שטח" / "היצע מול ביקוש" would check an empty round and say "✓ everything is fine"
  // (and let "הבא" through) — they wait instead.
  const planReady = !audienceLoading && !audienceError && !planLoading && !planError && planLoadedFor === planInputs;
  useEffect(() => {
    if (planReady) return;
    setFieldDaysStatus({ ok: false, loading: true });
    setCapacityStatus({ ok: false, loading: true });
  }, [planReady]);

  // Schools whose plan has an in-person month inside the round (🏫).
  const planPhysicalIds = useMemo(
    () => planRows.filter(r => !excludedIds.has(r.school_id) && Object.values(r.parts).some(p => p.physical_months?.length)).map(r => r.school_id),
    [planRows, excludedIds],
  );
  const planPhysicalSet = useMemo(() => new Set(planPhysicalIds), [planPhysicalIds]);
  useEffect(() => {
    if (stepKey !== "constraints" || round || physicalPrefilledRef.current || !planPhysicalIds.length || planMode !== "plan") return;
    physicalPrefilledRef.current = true;
    setHasPhysical(true);
    setPhysicalIds(prev => Array.from(new Set([...prev, ...planPhysicalIds])));
  }, [stepKey, round, planPhysicalIds, planMode]);

  const { save: roundSave, modal: conflictsModal } = useRoundSave();
  const [visitorConflicts, setVisitorConflicts] = useState(null); // schools for the "מי מגיע לשטח?" window

  // An existing round keeps the answer at once (like its dashboard); a new one saves it on creation.
  // Only that school's numbers are loaded again.
  async function decideMeeting(meetingId, counts, schoolId) {
    const next = { ...decisions, [meetingId]: counts };
    setPlanError("");
    try {
      if (round) await axios.post(`/rounds/${round.id}/meeting-decision`, { meeting_id: meetingId, counts });
      const inputs = planInputsRef.current;
      const r = await axios.post("/rounds/plan-preview", planBody({ only_school_ids: [schoolId], counted_meetings: next }));
      if (planInputsRef.current !== inputs) return; // the round's details changed meanwhile
      const row = (r.data?.schools || [])[0];
      setDecisions(d => ({ ...d, [meetingId]: counts }));
      if (row) setPlanRows(rows => rows.map(x => x.school_id === schoolId ? row : x));
    } catch {
      setDecideError("התשובה לא נשמרה. נסו שוב.");
      return;
    }
    setDecideError("");
  }

  // One school again after its card's plan or a meeting's status changed in the "כמה פגישות" step;
  // clearParts = parts whose number typed for this round is dropped (the card's plan applies now).
  // "הוסף בכל זאת" / its ✕ (RoundPlanStep): the school's row is computed again with the new map.
  async function setPartAddition(schoolId, part, entry) {
    const mine = { ...(partAdditions[schoolId] || {}) };
    if (entry) mine[part] = entry; else delete mine[part];
    const next = { ...partAdditions };
    if (Object.keys(mine).length) next[schoolId] = mine; else delete next[schoolId];
    const inputs = planInputsRef.current;
    // Recorded only once the row came back — a failed request leaves nothing half-added.
    const r = await axios.post("/rounds/plan-preview", planBody({ only_school_ids: [schoolId], part_additions: next }));
    setPartAdditions(next);
    if (planInputsRef.current !== inputs) return;
    const row = (r.data?.schools || [])[0];
    if (row) setPlanRows(rows => rows.map(x => x.school_id === schoolId ? row : x));
    if (!entry) {
      setPlanAnswers(prev => {
        if (!prev[schoolId]?.[part]) return prev;
        const left = { ...prev[schoolId] };
        delete left[part];
        return { ...prev, [schoolId]: left };
      });
    }
  }

  async function reloadPlanSchool(schoolId, clearParts) {
    const inputs = planInputsRef.current;
    const r = await axios.post("/rounds/plan-preview", planBody({ only_school_ids: [schoolId] }));
    if (planInputsRef.current !== inputs) return;
    const row = (r.data?.schools || [])[0];
    if (row) setPlanRows(rows => rows.map(x => x.school_id === schoolId ? row : x));
    if (clearParts.length) {
      setPlanAnswers(prev => {
        if (!prev[schoolId]) return prev;
        const mine = { ...prev[schoolId] };
        for (const part of clearParts) if (mine[part]) mine[part] = { ...mine[part], planned_in: undefined, months: undefined };
        return { ...prev, [schoolId]: mine };
      });
    }
  }

  function rulesPayload() {
    if (planOnly) return { plan_only: true };
    return customRule ? { rule: cleanRule(customRule), override: ruleOverride } : null;
  }

  function requirementPayload() {
    return {
      meeting_service_type: type, gefen_current_split: type === "by_service" ? split : null,
      gefen_current_same_split: type === "by_service" ? (sameSplit || "combined") : null,
      gefen_current_split_by_school: type === "by_service" && Object.keys(customGc).length ? customGc : null,
      count_per_school: planMode === "plan" ? 1 : count, stage_scope: hasSixYear && type !== "current" ? stageScope : null,
      stage_scope_by_school: hasSixYear && type !== "current" && customCount ? customScopes : null,
    };
  }

  const physPreviewInputs = JSON.stringify([academicYear, startDate, endDate, type, split, stageScope, customScopes,
    previewSchools.map(s => s.school_id).sort(), exclusions]);
  useEffect(() => {
    if (!["constraints", "summary"].includes(stepKey) || audienceLoading || audienceError || !previewSchools.length) return;
    let stale = false;
    setPhysPreview(null);
    setPhysPreviewError(false);
    axios.post("/rounds/physical-preview", {
      academic_year: academicYear, start_date: startDate, end_date: endDate, school_ids: previewSchools.map(s => s.school_id),
      requirement: requirementPayload(), advisor_exclusions: exclusions || {}, part_additions: partAdditions,
      advisor_choices: advisorChoices,
    })
      .then(r => {
        if (stale) return;
        setPhysPreview({
          schools: new Map((r.data?.schools || []).map(x => [x.school_id, x.parts])),
          conflicts: new Map((r.data?.conflicts || []).map(x => [x.school_id, x])),
          advisors: r.data?.advisors || {},
        });
      })
      .catch(() => { if (!stale) setPhysPreviewError(true); });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stepKey === "constraints" || stepKey === "summary", physPreviewInputs, audienceLoading, audienceError, physPreviewRetry]);

  // "מי מגיע לשטח": an answer is copied to the other unanswered schools with the same two advisor lists.
  function chooseVisitor(sid, choice) {
    const conflict = physPreview?.conflicts.get(sid);
    if (!conflict) return;
    const key = c => `${c.gefen.map(a => a.id).sort()}|${c.current.map(a => a.id).sort()}`;
    setPhysicalVisitors(prev => {
      const next = { ...prev, [sid]: visitorIds(conflict, choice) };
      for (const [other, c] of physPreview.conflicts) {
        if (other !== sid && physicalIdSet.has(other) && !visitorChoice(c, prev[other]) && key(c) === key(conflict)) next[other] = visitorIds(c, choice);
      }
      return next;
    });
  }

  // Before creating: physical גפן+שוטף schools with two different advisors must say who visits.
  async function submit() {
    if (!allValid) { setAttempted(true); return; }
    // A round by the work plan marks each meeting (who goes follows from it) — no "who visits" question.
    if (planMode !== "plan" && hasPhysical && physicalIdsInRound.length && ["by_service", "gefen_current"].includes(type)) {
      setSaving(true);
      setError("");
      try {
        const r = await axios.post("/rounds/physical-check", {
          academic_year: academicYear, school_ids: physicalIdsInRound, requirement: requirementPayload(), advisor_exclusions: exclusions || {},
        });
        const conflicts = r.data?.schools || [];
        // Editing: schools already answered keep their answer; the window opens only for new ones.
        const known = { ...(round?.physical_visitors || {}), ...physicalVisitors };
        if (conflicts.some(s => !known[s.school_id])) {
          setVisitorConflicts(conflicts);
          return;
        }
        if (conflicts.length) {
          await create(Object.fromEntries(conflicts.map(s => [s.school_id, known[s.school_id]])));
          return;
        }
      } catch {
        setError("בדיקת בתי הספר הפיזיים נכשלה — נסו שוב.");
        return;
      } finally {
        setSaving(false);
      }
    }
    await create({});
  }

  async function create(physicalVisitors) {
    setSaving(true);
    setError("");
    try {
      const common = {
        name: name.trim(), start_date: startDate, end_date: endDate,
        requirement: requirementPayload(),
        // By plan: the server derives the in-person schools from the 🏫 marks in school_plan.
        physical_school_ids: hasPhysical && planMode !== "plan" ? physicalIdsInRound : [],
        physical_visitors: hasPhysical && planMode !== "plan" ? physicalVisitors : {},
        advisor_exclusions: exclusions || {},
        part_additions: type === "by_service" ? partAdditions : {},
        advisor_choices: advisorChoices,
        ...(planOnly || customRule ? { meeting_rules: rulesPayload() } : {}),
        excluded_school_ids: [...excludedIds],
        ...(planMode === "plan" ? { school_plan: planPayload(planRows, planAnswers, excludedIds) } : {}),
        ...(planMode === "plan" && !round ? { capacity_acked_short: capacityStatus.ackedShort || [] } : {}),
      };
      let res;
      if (round) {
        // The school list is rebuilt only from a changed filter or selection.
        const audienceFields = !audienceChanged ? {} : audienceMode === "manual" ? { manual_school_ids: manualIds } : { criteria, manual_add_ids: manualAddIds };
        // Refused when the round's tasks ask for something the new settings don't include → the
        // "בעיות" window, and the same save again with the decisions.
        await roundSave(
          resolutions => axios.patch(`/rounds/${round.id}`, { ...common, ...audienceFields, conflict_resolutions: resolutions }),
          r => onCreated(r.data),
          err => { throw err; },
        );
        return;
      } else {
        if (!planOnly && customRule && orgRule === null && canSaveOrgRule && saveOrgRule) {
          await axios.put("/org-settings/meeting-rules", { rule: cleanRule(customRule) });
        }
        res = await axios.post("/rounds/", {
          ...common, counted_meetings: decisions, academic_year: academicYear, plan_mode: planMode === "plan" ? "plan" : null,
          criteria: audienceMode === "filter" ? criteria : null,
          manual_school_ids: audienceMode === "manual" ? manualIds : null,
          manual_add_ids: audienceMode === "filter" ? manualAddIds : [],
          draft_id: draftRow?.id || null,
        });
      }
      onCreated(res.data);
    } catch (e) {
      const detail = e.response?.data?.detail;
      setError(typeof detail === "string" ? detail
        : detail?.code === "missing_plan" ? `${detail.message}: ${(detail.schools || []).map(x => x.school_name).join(", ")}`
        : round ? "שמירת השינויים נכשלה — נסו שוב." : "יצירת הסבב נכשלה — נסו שוב.");
    } finally {
      setSaving(false);
    }
  }

  // --- draft: kept only when asked to ---
  const payload = {
    name, academicYear, startDate, endDate, audienceMode, groups, manualIds, manualAddIds, excludedIds: [...excludedIds],
    requirement: { meeting_service_type: type, gefen_current_split: split, count_per_school: count, stage_scope: stageScope, stage_scope_by_school: scopeBySchool,
      gefen_current_same_split: sameSplit, gefen_current_split_by_school: gcBySchool },
    planMode, planAnswers, planFlags, zeroOk, decisions, customRule, ruleOverride, saveOrgRule, planOnly, hasPhysical, physicalIds, physicalVisitors,
    capacityAcks, workConfirm, calendar, partAdditions, advisorPicks, stepsV: 2,
  };
  const snapshot = JSON.stringify(payload);
  // What's saved (or the starting point). The org's list of self-scheduling advisors is filled in by
  // itself when its step first opens — that isn't a change.
  const savedSnapshot = useRef(null);
  const savedExclusions = useRef(undefined);
  if (savedSnapshot.current === null) savedSnapshot.current = snapshot;
  if (savedExclusions.current === undefined && exclusions !== undefined) savedExclusions.current = JSON.stringify(exclusions);
  const dirty = savedSnapshot.current !== snapshot
    || (exclusions !== undefined && savedExclusions.current !== JSON.stringify(exclusions));

  async function saveDraft(force = false) {
    setSaving(true);
    setDraftError("");
    setDraftNotice("");
    try {
      const body = {
        name, academic_year: academicYear, expected_updated_at: force ? null : draftRow?.updated_at || null,
        payload: { ...payload, exclusions, step, planInputs: planInputsRef.current, physicalPrefilled: physicalPrefilledRef.current },
      };
      const res = draftRow ? await axios.put(`/rounds/drafts/${draftRow.id}`, body) : await axios.post("/rounds/drafts", body);
      setDraftRow({ id: res.data.id, updated_at: res.data.updated_at });
      savedSnapshot.current = snapshot;
      savedExclusions.current = exclusions === undefined ? undefined : JSON.stringify(exclusions);
      setDraftConflict(null);
      setDraftNotice("הטיוטה נשמרה. אפשר לצאת ולהמשיך ביום אחר.");
      return true;
    } catch (e) {
      const detail = e.response?.data?.detail;
      if (detail?.code === "draft_changed") setDraftConflict(detail);
      else if (e.response?.status === 404) { setDraftRow(null); setDraftError("הטיוטה נמחקה בינתיים על ידי מישהו אחר. לחצו שוב על \"שמירת טיוטה\" כדי לשמור אותה מחדש."); }
      else setDraftError("שמירת הטיוטה נכשלה. נסו שוב.");
      return false;
    } finally {
      setSaving(false);
    }
  }

  function requestClose() {
    if (saving) return;
    if (dirty) setLeaving(true);
    else onClose();
  }
  useEffect(() => {
    if (!guardRef) return;
    guardRef.current = {
      hasUnsaved: () => dirty,
      save: async () => {
        if (!round) return saveDraft();
        setError("שינויים בסבב קיים נשמרים רק ב\"שמור שינויים\" שבשלב הסיכום.");
        return false;
      },
      discard: () => onClose(),
    };
    return () => { guardRef.current = null; };
  });
  useEffect(() => {
    if (!dirty) return;
    const warn = e => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const planTotals = useMemo(() => {
    const out = { total: 0, byPart: {}, added: 0, left: 0 };
    for (const row of planRows) {
      if (excludedIds.has(row.school_id)) continue;
      for (const [type, n] of Object.entries(rowMeetings(row, planAnswers))) {
        out.total += n;
        out.byPart[type] = (out.byPart[type] || 0) + n;
      }
      for (const part of Object.keys(row.parts)) {
        if (row.parts[part].carried > 0) out[partAnswer(row, part, planAnswers).offer ? "added" : "left"] += row.parts[part].carried;
      }
    }
    return out;
  }, [planRows, planAnswers, excludedIds]);

  const invalid = cond => attempted && !cond ? "border border-red-400 rounded-lg p-1.5 -m-1.5" : "";

  const roundAdvisorIds = useMemo(
    () => new Set(previewSchools.flatMap(s => Object.values(s.advisors || {}).flat())), [previewSchools]);
  // What marking an advisor means in this round: the schools whose meeting with them won't be asked.
  function exclusionImpact(id, types) {
    const n = previewSchools.filter(s => {
      const t = type === "by_service" ? s.service_type : type;
      return (t === "gefen_current" ? ["gefen", "current"] : t ? [t] : []).some(p =>
        (types.includes("all") || types.includes(p)) && (s.advisors?.[p === "takuma" ? "gefen" : p] || []).includes(id));
    }).length;
    return n === 0 ? "אין לזה השפעה בסבב הזה: אין בתי ספר שאמורים לקבוע איתו פגישה כזו."
      : n === 1 ? "בית ספר אחד בסבב לא יתבקש לקבוע איתו." : `${n} בתי ספר בסבב לא יתבקשו לקבוע איתו.`;
  }
  const byHandText = n => (n === 1 ? "אחד נוסף ידנית" : `${n} נוספו ידנית`);
  const excludedText = n => (n === 1 ? "אחד הוצא ידנית" : `${n} הוצאו ידנית`);
  const excludedInRound = candidates.length - previewSchools.length;
  const byHandCount = audienceMode === "filter" ? previewSchools.filter(x => !x.matches).length : 0;
  const summaryRows = [
    { key: "name", text: <>
      <b>{name}</b> · <bdi>{formatDateDMY(startDate)}</bdi> עד <bdi>{formatDateDMY(endDate)}</bdi>
      {" · "}תאריכים חסומים ושעות עבודה: <b>נבדקו</b>
      {blockInfo.hours && <> · <WeekSummary week={blockInfo.hours.days} />{Object.keys(blockInfo.hours.work_hours?.advisors || {}).length > 0 && ` · ${Object.keys(blockInfo.hours.work_hours.advisors).length} חריגות ליועצים`}</>}
      {summaryBlocked && (summaryBlocked.length === 0 ? " · אין תאריכים חסומים בתאריכי הסבב" : (
        <ul className="list-disc pr-5 mt-1">
          {summaryBlocked.map(r => (
            <li key={r.id}>
              תאריך חסום <bdi>{formatDateDMY(r.start_date)}{r.end_date !== r.start_date ? `–${formatDateDMY(r.end_date)}` : ""}</bdi>{r.reason ? ` (${r.reason})` : ""}: {r.affected === 0 ? "לא משפיע על בתי הספר בסבב" : r.affected === 1 ? "משפיע על בית ספר אחד בסבב" : `משפיע על ${r.affected} בתי ספר בסבב`}
            </li>
          ))}
        </ul>
      ))}
    </> },
    { key: "schools", text: <><b>{previewSchools.length} בתי ספר</b>{byHandCount > 0 && ` · ${byHandText(byHandCount)}`}{excludedInRound > 0 && ` · ${excludedText(excludedInRound)}`}</> },
    { key: "need", text: <>סוג הפגישה: <b>{TYPE_PILLS.find(o => o.value === type)?.label}</b>{hasSixYear && type !== "current" && stageScope && <> · שש-שנתיים: {STAGE_SCOPE_OPTIONS.find(o => o.value === stageScope)?.label}{customCount > 0 && ` (${customCount} בהתאמה אישית)`}</>}{type === "by_service" && gcSchools.length > 0 && <>
      {" · גפן+שוטף: "}
      {gcDiffSchools.length > 0 && <>יועצים שונים — {GEFEN_CURRENT_SPLIT_OPTIONS.find(o => o.value === split)?.label || "—"}{gcCustomCount("diff") > 0 && ` (${gcCustomCount("diff")} בהתאמה אישית)`}</>}
      {gcDiffSchools.length > 0 && gcSameSchools.length > 0 && "; "}
      {gcSameSchools.length > 0 && <>אותו יועץ — {sameSplit === "separate" ? "פגישות נפרדות" : "פגישה משותפת אחת"}{gcCustomCount("same") > 0 && ` (${gcCustomCount("same")} בהתאמה אישית)`}</>}
    </>}</> },
    { key: "need", text: planOnly ? <>מה נחשב פגישה: <b>{planMode === "fixed" ? "כל פגישה בתקופת הסבב" : "רק לפי תוכנית העבודה"}</b> (לא בודקים מה היה לפני הסבב)</>
      : <>מה נחשב פגישה: {ruleSummary(customRule || orgRule || {}) || "לפי הכלל שנקבע"}</> },
    { key: "advisors", text: !Object.keys(exclusions || {}).length ? "אין יועצים שקובעים לעצמם"
      : Object.keys(exclusions).length === 1 ? "יועץ אחד קובע לעצמו" : `${Object.keys(exclusions).length} יועצים קובעים לעצמם` },
    planMode === "plan"
      ? { key: "plan", text: planLoading ? "טוען את מספר הפגישות..." : <>
          <b>{planTotals.total} פגישות</b>: {Object.entries(planTotals.byPart).map(([p, n]) => `${n} ${PLAN_PART_LABELS[p] || p}`).join(", ")}
          {(planTotals.added > 0 || planTotals.left > 0) && ` · חסרות מלפני הסבב: ${planTotals.added} נוספו, ${planTotals.left} לא`}
        </> }
      : { key: "need", text: <><b>{count === 1 ? "פגישה אחת" : `${count} פגישות`}</b> לכל בית ספר</> },
    planMode === "plan"
      ? { key: "fielddays", text: (() => {
          if (fieldDaysStatus.loading) return "טוען את ימי השטח...";
          const schools = Object.keys(fieldMeetings).length;
          if (!schools) return "כל הפגישות מרחוק";
          const n = fieldDaysStatus.meetings || 0;
          return <><b>{n === 1 ? "פגישה פיזית אחת" : `${n} פגישות פיזיות`}</b> ב{schools === 1 ? "בית ספר אחד" : `־${schools} בתי ספר`} · {fieldDaysStatus.days || 0} ימי שטח</>;
        })() }
      : { key: "constraints", text: hasPhysical ? <><b>{physicalIdsInRound.length} בתי ספר</b> בפגישה פיזית</> : "כל הפגישות מרחוק" },
    ...(planMode === "plan" ? [{ key: "capacity", text: (() => {
      const { short = 0, unknown = 0, risk = 0, advisors = 0 } = capacityStatus;
      if (capacityStatus.loading) return "היצע מול ביקוש: בודק...";
      if (!advisors) return "היצע מול ביקוש: אין מה לבדוק";
      if (!short && !unknown) return <>היצע מול ביקוש: <b>לכל {advisors === 1 ? "היועץ" : `${advisors} היועצים`} יש מספיק זמן</b>{risk > 0 && ` · ${risk} כמעט מלאים`}</>;
      return <>היצע מול ביקוש: {short > 0 && <b>{short === 1 ? "חוסר אחד" : `${short} חוסרים`}</b>}{short > 0 && unknown > 0 && " · "}{unknown > 0 && <b>{unknown === 1 ? "יומן אחד לא נקרא" : `${unknown} יומנים לא נקראו`}</b>} — אושר להמשיך</>;
    })() }] : []),
  ].map((row, i) => ({ ...row, id: i }));
  const wide = stepKey === "schools" || stepKey === "plan" || stepKey === "capacity" || (stepKey === "constraints" && hasPhysical);
  return createPortal(
    <div className="fixed inset-0 z-[60] bg-slate-50" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-setup-title"
        onKeyDown={e => { if (e.target.closest('[role="dialog"]') === ref.current) handleKeyDown(e); }} className="h-full flex flex-col">
        <header className="bg-white border-b border-slate-200 px-6 pt-4 pb-3 flex flex-col gap-3">
          <div className="flex items-center justify-between gap-4">
            <h2 id="round-setup-title" className="text-xl font-bold text-slate-800">
              {round ? "עריכת הסבב" : "סבב פגישות חדש"}{name.trim() && <span className="font-normal text-slate-600">: {name}</span>}
              {!round && <span className="text-sm font-normal text-slate-600"> · טיוטה. שום דבר לא נשלח לבתי הספר.</span>}
            </h2>
            <button type="button" onClick={requestClose} className={`${ghostBtn} text-sm whitespace-nowrap`}>יציאה</button>
          </div>
          <nav aria-label="שלבים">
            <ol className="flex gap-1 overflow-x-auto">
              {stepKeys.map((k, i) => {
                const current = k === stepKey;
                const open = canOpen(i);
                return (
                  <li key={k} className="shrink-0">
                    <button type="button" aria-current={current ? "step" : undefined} disabled={!open && !current} onClick={() => goTo(k)}
                      className={`text-sm px-3 py-1.5 rounded-lg whitespace-nowrap ${current ? "bg-blue-600 text-white font-semibold" : open ? "text-slate-800 hover:bg-slate-100" : "text-slate-500 cursor-not-allowed"}`}>
                      {i + 1}. {STEP_LABELS[k]}
                    </button>
                  </li>
                );
              })}
            </ol>
          </nav>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto">
        <div className={`mx-auto px-6 py-5 flex flex-col gap-4 text-sm ${stepKey === "schools" || stepKey === "plan" || stepKey === "fielddays" ? "h-full max-w-[1800px]" : wide ? "max-w-6xl" : "max-w-3xl"}`}>
          {stepKey === "name" && (
            // Each area in a black rounded box, a blank line between them.
            <div className="flex flex-col gap-6">
              <div className={`${NEED_BOX} sm:flex-row sm:items-end sm:gap-6`}>
                <div className="flex flex-col gap-1 w-full sm:max-w-md">
                  <label htmlFor="round-name" className="text-base font-bold text-slate-800">שם הסבב</label>
                  <input id="round-name" value={name} onChange={e => setName(e.target.value)} placeholder='למשל: פגישות דצמבר'
                    className={`text-sm border rounded-lg px-3 py-2 ${attempted && !name.trim() ? "border-red-400" : "border-black"}`} />
                </div>
                <div className="flex flex-col gap-1">
                  <span className="text-base font-bold text-slate-800">שנת לימודים</span>
                  {round ? <span className="text-sm py-2">{academicYear}</span> : <AcademicYearSelector value={academicYear} onChange={setAcademicYear} />}
                </div>
              </div>

              <div role="group" aria-labelledby="round-range" className={NEED_BOX}>
                <h3 id="round-range" className="text-base font-bold text-slate-800">הגדירו טווח תאריכים לפגישות הסבב</h3>
                <div className="grid grid-cols-2 gap-3">
                  <div className="flex flex-col gap-1">
                    <label htmlFor="round-start" className="text-sm font-medium text-black">מתאריך</label>
                    <DirectStyleDateInput id="round-start" value={startDate} onChange={setStartDate} invalid={attempted && !startDate} />
                  </div>
                  <div className="flex flex-col gap-1">
                    <label htmlFor="round-end" className="text-sm font-medium text-black">עד תאריך</label>
                    <DirectStyleDateInput id="round-end" value={endDate} onChange={setEndDate} minDate={startDate || undefined} invalid={(attempted && !endDate) || (startDate && endDate && startDate > endDate)} />
                  </div>
                </div>
                <p className="text-sm text-slate-500">כל פגישה מתאימה בתקופה הזו נספרת לסבב — גם כזו שנקבעה בטלפון או במשימה אחרת.</p>
                {round && (
                  <p role="note" className="text-sm bg-amber-50 text-amber-900 rounded-lg px-3 py-2">
                    עריכה משנה את הגדרת הסבב וחלה גם על המשימות שלו. אם משימה כבר ביקשה משהו שההגדרות החדשות לא כוללות, לפני השמירה תיפתח חלונית "בעיות" ותוכלו להחליט מה לעשות.
                  </p>
                )}
              </div>

              {/* Blocked dates + working hours of the round's dates (each in its own box). */}
              {startDate && endDate && startDate <= endDate ? (
                <RoundBlockedHoursStep startDate={startDate} endDate={endDate} showCounts={false}
                  confirmed={workConfirm} setConfirmed={setWorkConfirm} onInfo={info => setBlockInfo(prev => ({ ...prev, ...info }))}
                  onHoursDirty={setHoursDirty} />
              ) : (
                <p className="text-slate-600">אחרי שתבחרו תאריכים יופיעו כאן התאריכים החסומים ושעות העבודה של התקופה.</p>
              )}
              {attempted && !round && !hoursDirty && !workConfirm && startDate && endDate && (
                <p role="alert" className="text-red-700">סמנו "בדקתי את התאריכים החסומים ואת שעות העבודה" כדי להמשיך.</p>
              )}
            </div>
          )}

          {stepKey === "schools" && (
            <RoundAudienceStep mode={audienceMode} setMode={setAudienceMode} groups={groups} setGroups={setGroups}
              defaultConditions={DEFAULT_CONDITIONS} fieldOptions={fieldOptions} allSchools={allSchools}
              schools={audience} candidates={candidates} editing={!!round && !audienceChanged} loading={audienceLoading} error={audienceError} onRetry={() => setAudienceRetry(n => n + 1)}
              manualIds={manualIds} setManualIds={setManualIds} manualAddIds={manualAddIds} setManualAddIds={setManualAddIds}
              excludedIds={excludedIds} setExcludedIds={setExcludedIds} attempted={attempted} />
          )}

          {stepKey === "need" && (
            // Each question in a box of its own (black, rounded), a blank line between them.
            <div className="flex flex-col gap-6">
              <div role="group" aria-labelledby="need-types" className={NEED_BOX}>
                <h3 id="need-types" className="text-sm font-medium text-black">אילו פגישות לקבוע?</h3>
                <div className={`flex flex-wrap gap-2 ${invalid(type)}`}>
                  {TYPE_PILLS.map(o => (
                    <button key={o.value} type="button" aria-pressed={type === o.value} onClick={() => setType(o.value)} className={pill(type === o.value)}>{o.label}</button>
                  ))}
                </div>
              </div>

              <div role="group" aria-labelledby="need-count" className={NEED_BOX}>
                <h3 id="need-count" className="text-sm font-medium text-black">כמה פגישות כל בית ספר צריך בתקופה?</h3>
                {round ? (
                  <p className="text-sm text-slate-700">{planMode === "plan" ? "לפי תוכנית העבודה של כל בית ספר" : "מספר קבוע לכל בית ספר"}</p>
                ) : (
                  <div className={`flex flex-wrap gap-2 ${invalid(planMode)}`}>
                    <button type="button" aria-pressed={planMode === "plan"} onClick={() => setPlanMode("plan")} className={pill(planMode === "plan")}>לפי תוכנית העבודה בכרטיס</button>
                    <button type="button" aria-pressed={planMode === "fixed"} onClick={() => setPlanMode("fixed")} className={pill(planMode === "fixed")}>מספר קבוע לכל בית ספר</button>
                  </div>
                )}
                {planMode === "plan" && (
                  <p className="text-sm text-slate-600">
                    כל בית ספר יתבקש לקבוע את הפגישות שמסומנות לו בתוכנית העבודה לתקופת הסבב. בשלב הבא תראו את הרשימה, ותוכלו לשנות.
                  </p>
                )}
                {planMode === "fixed" && (
                  <div className="flex flex-col gap-1 w-48">
                    <label htmlFor="round-count" className="text-sm font-medium text-black">כמה פגישות לכל בית ספר?</label>
                    <select id="round-count" value={count} onChange={e => setCount(Number(e.target.value))} className="text-sm border border-black rounded-lg px-2.5 py-1.5">
                      {COUNT_OPTIONS.map(n => <option key={n} value={n}>{n}</option>)}
                    </select>
                  </div>
                )}
              </div>

              {type === "by_service" && (
                <div role="group" aria-labelledby="need-gc" className={NEED_BOX}>
                  <h3 id="need-gc" className="font-bold text-black">בתי ספר עם סוג שירות גפן+שוטף</h3>
                  <div role="group" aria-labelledby="need-gc-diff" className="flex flex-col gap-1.5">
                    <p id="need-gc-diff" className="text-sm font-medium text-black">
                      כשישנם יועצים שונים לגפן ולשוטף, כמה פגישות יש לקבוע? <span className="text-red-600">(שדה חובה)</span>
                    </p>
                    <div className={`flex flex-wrap gap-2 ${invalid(split)}`}>
                      {GEFEN_CURRENT_SPLIT_OPTIONS.map(o => (
                        <button key={o.value} type="button" aria-pressed={split === o.value} onClick={() => setSplit(o.value)} className={`${pill(split === o.value)}${split === o.value ? "" : " bg-white"}`}>{o.label}</button>
                      ))}
                      {gcDiffSchools.length > 0 && (
                        <button type="button" onClick={() => setGcCustomizing("diff")}
                          className={`${pill(false)} ${gcCustomCount("diff") ? "border-blue-600 text-blue-700 bg-blue-50 font-semibold" : "bg-white"}`}>
                          התאמה אישית{gcCustomCount("diff") ? ` (${gcCustomCount("diff")})` : ""}
                        </button>
                      )}
                    </div>
                  </div>
                  {gcSameSchools.length > 0 && (
                    <div role="group" aria-labelledby="need-gc-same" className="flex flex-col gap-1.5 mt-3">
                      <p id="need-gc-same" className="text-sm font-medium text-black">
                        כשאותו היועץ מלווה גם בגפן וגם בשוטף, כמה פגישות יש לקבוע? <span className="text-red-600">(שדה חובה)</span>
                      </p>
                      <div className={`flex flex-wrap gap-2 ${invalid(sameSplit)}`}>
                        {[{ value: "separate", label: "פגישות נפרדות" }, { value: "combined", label: "פגישה משותפת אחת" }].map(o => (
                          <button key={o.value} type="button" aria-pressed={sameSplit === o.value} onClick={() => setSameSplit(o.value)} className={`${pill(sameSplit === o.value)}${sameSplit === o.value ? "" : " bg-white"}`}>{o.label}</button>
                        ))}
                        <button type="button" onClick={() => setGcCustomizing("same")}
                          className={`${pill(false)} ${gcCustomCount("same") ? "border-blue-600 text-blue-700 bg-blue-50 font-semibold" : "bg-white"}`}>
                          התאמה אישית{gcCustomCount("same") ? ` (${gcCustomCount("same")})` : ""}
                        </button>
                      </div>
                      {gcSameSchools.some(x => x.gc_separate_card) && (
                        <p className="text-sm text-slate-600">בית ספר שבכרטיס שלו מסומן "פגישות גפן ושוטף נקבעות בנפרד" — נפרדות, אלא אם תבחרו לו אחרת ב"התאמה אישית".</p>
                      )}
                      {gcCoordinatorsDiffer > 0 && (
                        <p className="text-sm text-amber-900 bg-amber-50 rounded-md px-2 py-1">
                          ⚠ ל{gcCoordinatorsDiffer === 1 ? "בית ספר אחד" : `־${gcCoordinatorsDiffer} בתי ספר`} מתאם פגישות שונה לגפן ולשוטף — בפגישה משותפת תצטרכו לבחור למי לשלוח את הבקשה. אפשר לראות אותם ב"התאמה אישית".
                        </p>
                      )}
                    </div>
                  )}
                </div>
              )}

              {hasSixYear && type !== "current" && (
                <div role="group" aria-labelledby="need-six" className={NEED_BOX}>
                  <h3 id="need-six" className="text-sm font-medium text-black">בתי ספר שש-שנתיים: לאילו חטיבות לקבוע? <span className="text-red-600">(שדה חובה)</span></h3>
                  <div className={`flex flex-wrap gap-2 ${invalid(stageScope)}`}>
                    {STAGE_SCOPE_OPTIONS.map(o => (
                      <button key={o.value} type="button" aria-pressed={stageScope === o.value} onClick={() => setStageScope(o.value)}
                        className={`text-sm px-2.5 py-1.5 rounded-lg border ${stageScope === o.value ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-black text-black hover:bg-slate-50"}`}>{o.label}</button>
                    ))}
                    <button type="button" onClick={() => setCustomizing(true)}
                      className={`text-sm px-2.5 py-1.5 rounded-lg border ${customCount ? "border-blue-600 text-blue-700 bg-blue-50 font-semibold" : "border-black text-black hover:bg-slate-50"}`}>
                      התאמה אישית{customCount ? ` (${customCount})` : ""}
                    </button>
                  </div>
                  <p className="text-slate-600">
                    הבחירה חלה על {sixYearSchools.length === 1 ? "בית הספר השש-שנתי" : `${sixYearSchools.length} בתי הספר השש-שנתיים`} בסבב. ב"התאמה אישית" אפשר לקבוע אחרת לכל בית ספר.
                  </p>
                  {attempted && !stageScope && customCount > 0 && <p role="alert" className="text-red-600">יש לבחור גם אפשרות שתחול על בתי הספר שלא נבחרו בהתאמה האישית.</p>}
                </div>
              )}

              {/* Always open: what counts as a meeting matters. */}
              {(!round || customRule || roundPlanOnly) && (
                <div role="group" aria-labelledby="need-rule"
                  className={`${NEED_BOX} ${attempted && !planOnly && (customRule ? !isRuleComplete(customRule) : (!round || roundPlanOnly) && !orgRule) ? "border-red-500!" : ""}`}>
                  <h3 id="need-rule" className="text-sm text-black"><b>איך לקבוע כמה פגישות לבקש מכל בית ספר?</b></h3>
                  <div role="radiogroup" aria-labelledby="need-rule" className="flex flex-col gap-2">
                    {[[true, planMode === "fixed" ? "כל פגישה בתקופת הסבב נחשבת (מומלץ)" : "רק לפי תוכנית העבודה (מומלץ)",
                      planMode === "fixed"
                        ? "כל פגישה שנקבעה או התקיימה בתאריכי הסבב נחשבת, בכל אורך. לא בודקים מה היה לפני הסבב."
                        : "בית הספר יתבקש לכל פגישה שכתובה בתוכנית העבודה שלו לתקופת הסבב. לא בודקים מה היה לפני הסבב. פגישה שכבר נקבעה בתוך תקופת הסבב נחשבת, ולא תתבקש שוב."],
                      [false, "לבדוק גם מה היה לפני הסבב", "עונים על כמה שאלות: אילו פגישות לספור, ומה לעשות כשלפני הסבב חסרו פגישות או היו יותר."]].map(([v, title, text]) => (
                      <label key={String(v)} htmlFor={`need-plan-only-${v}`}
                        className={`flex items-start gap-2 rounded-xl border px-3 py-2 cursor-pointer ${planOnly === v ? "border-blue-500 bg-blue-50" : "border-slate-200 hover:bg-slate-50"}`}>
                        <input id={`need-plan-only-${v}`} type="radio" name="need-plan-only" checked={planOnly === v} onChange={() => setPlanOnly(v)} className="mt-1 accent-blue-600" />
                        <span><b className="block text-slate-900">{title}</b><span className="text-sm text-slate-700">{text}</span></span>
                      </label>
                    ))}
                  </div>
                  {!planOnly && (<>
                  <h4 className="text-sm text-black mt-2">
                    <b>אילו פגישות המערכת תספור בסבב הזה? </b>
                    {customRule ? null
                      : orgRule === undefined ? "טוען..." : orgRule === false ? "הטעינה נכשלה. אפשר לקבוע לסבב הזה."
                      : orgRule ? `לפי מה שהארגון קבע: ${ruleSummary(orgRule)}` : <span className="text-red-600">לפני שממשיכים צריך לקבוע פעם אחת. הבחירה תישמר לסבבים הבאים.</span>}
                  </h4>
                  {/* Shown open with the organization's answers; changing one makes it this round's own rule. */}
                  <div id="round-rule" className="flex flex-col gap-3">
                    {orgRule === undefined ? null : (
                      <>
                        {!orgRule && !customRule && <RulesIntro />}
                        {orgRule && !customRule && <p className="text-sm text-slate-600">אלה התשובות שהארגון קבע. שינוי של תשובה כאן חל על הסבב הזה בלבד.</p>}
                        <MeetingRulesEditor value={customRule || orgRule || EMPTY_RULE} onChange={setCustomRule} idPrefix="round-rule" showPreview
                          missing={attempted && (customRule || !orgRule) ? firstMissing(customRule || EMPTY_RULE) : null} />
                        {attempted && customRule && !isRuleComplete(customRule) && <p role="alert" className="text-sm text-red-600">נשארה שאלה בלי תשובה — היא מסומנת באדום.</p>}
                      </>
                    )}
                    {customRule && (
                      <>
                        <label className="flex items-center gap-2 cursor-pointer w-fit">
                          <input type="checkbox" checked={ruleOverride} onChange={e => setRuleOverride(e.target.checked)} className="accent-blue-600" />
                          לשנות גם לבתי ספר שנקבע להם אחרת בכרטיס
                        </label>
                        {!round && orgRule === null && canSaveOrgRule && (
                          <label className="flex items-center gap-2 cursor-pointer w-fit">
                            <input type="checkbox" checked={saveOrgRule} onChange={e => setSaveOrgRule(e.target.checked)} className="accent-blue-600" />
                            לשמור את הבחירה גם לסבבים הבאים
                          </label>
                        )}
                        {!round && orgRule && (
                          <button type="button" onClick={() => { setCustomRule(null); setRuleOverride(false); }} className="text-sm text-slate-500 hover:underline w-fit">חזרה למה שהארגון קבע</button>
                        )}
                      </>
                    )}
                  </div>
                  </>)}
                </div>
              )}
            </div>
          )}

          {stepKey === "advisors" && (
            <div className="flex flex-col gap-8">
              <AdvisorExclusionsEditor value={exclusions} onChange={setExclusions} users={orgUsers} idPrefix="round-exclusions"
                impact={exclusionImpact} firstIds={roundAdvisorIds} firstLabel="מלווים בתי ספר בסבב" />
              {advisorQuestionsError ? (
                <p role="alert" className="text-red-700">
                  בדיקת בתי הספר עם יותר מיועץ מלווה אחד נכשלה.{" "}
                  <button type="button" onClick={() => setAudienceRetry(n => n + 1)} className="underline">נסו שוב</button>
                </p>
              ) : advisorQuestions === null ? (
                <p role="status" aria-label="בודק יועצים מלווים" className="text-slate-500">בודק אם יש בתי ספר עם יותר מיועץ מלווה אחד...</p>
              ) : advisorChoiceItems.length > 0 && (
                <section className="flex flex-col gap-2" aria-labelledby="round-advisor-choice-title">
                  <h3 id="round-advisor-choice-title" className="font-semibold text-slate-800">עם מי הפגישות?</h3>
                  <p className="text-sm text-slate-600">
                    בבתי הספר האלה מוגדר יותר מיועץ מלווה אחד מאותו סוג. בחרו מי מהם יבצע את הפגישה בסבב — או כולם יחד.
                    ימי השטח והשעות הפנויות ייבדקו רק למי שנבחר, וכך גם הקישור שבית הספר יקבל.
                  </p>
                  <AdvisorChoiceList items={advisorChoiceItems} picks={advisorPicks}
                    onChoose={(list, ids) => setAdvisorPicks(prev => withChoice(prev, list, ids))} />
                  {attempted && openAdvisorChoices.length > 0 && (
                    <p role="alert" className="text-red-700">בחרו עם מי הפגישה בכל בית ספר ברשימה כדי להמשיך.</p>
                  )}
                </section>
              )}
              <CalendarSection roundName={name} startDate={startDate} endDate={endDate} advisors={roundAdvisors} calendar={calendar} setCalendar={setCalendar} />
              {attempted && !round && !calendar.answer && <p role="alert" className="text-red-700">ענו על השאלה על יומני היועצים כדי להמשיך.</p>}
            </div>
          )}

          {stepKey === "plan" && (
            <RoundPlanStep rows={planRows} loading={planLoading} error={planError} answers={planAnswers} setAnswers={setPlanAnswers}
              excludedIds={excludedIds} setExcludedIds={setExcludedIds} overlaps={planOverlaps} attempted={attempted}
              onDecide={decideMeeting} decideError={decideError} onRetry={() => setPlanReload(n => n + 1)}
              academicYear={academicYear} startDate={startDate} months={planMonths} onSchoolChanged={reloadPlanSchool}
              flags={planFlags} setFlags={setPlanFlags} onTodoCount={setPlanTodoCount}
              zeroOk={zeroOk} setZeroOk={setZeroOk} zeroDefault={zeroDefault}
              canAddParts={type === "by_service"} partAdditions={partAdditions} onPartAddition={setPartAddition} orgUsers={orgUsers} />
          )}

          {planMode === "plan" && ["fielddays", "capacity"].includes(stepKey) && !planReady && (
            planError || audienceError
              ? <p role="alert" className="bg-red-50 text-red-800 rounded-lg px-3 py-2">{planError || "טעינת בתי הספר נכשלה."} <button type="button" className="underline" onClick={() => (planError ? setPlanReload(n => n + 1) : setAudienceRetry(n => n + 1))}>לנסות שוב</button></p>
              : <p role="status" aria-label="טוען את הפגישות של הסבב" className="text-slate-600">טוען את הפגישות של הסבב…</p>
          )}

          {planMode === "plan" && planReady && ["fielddays", "summary"].includes(stepKey) && (
            <div className={stepKey === "fielddays" ? "" : "hidden"}>
              <FieldDaysStep meetings={fieldMeetings} onStatus={setFieldDaysStatus} onMakeRemote={makeRemote} onAssign={assignFieldDays} onMoveMeeting={moveMeeting} onHoursPerDay={setFieldHoursPerDay}
                body={{ academic_year: academicYear, start_date: startDate, end_date: endDate, requirement: requirementPayload(), advisor_exclusions: exclusions || {}, part_additions: partAdditions, advisor_choices: advisorChoices }} />
              {/* The step's one summary line */}
              {stepKey === "fielddays" && !fieldDaysStatus.loading && (fieldDaysStatus.ok
                ? <p role="status" className="mt-3 bg-emerald-50 text-emerald-800 rounded-lg px-3 py-2">✓ לכל הפגישות הפיזיות נבחרו תאריכים.</p>
                : fieldDaysStatus.missing > 0 && (
                  <p role={attempted ? "alert" : "status"} className="mt-3 bg-red-50 text-red-800 rounded-lg px-3 py-2">
                    {fieldDaysStatus.missing === 1 ? "פגישה פיזית אחת עוד לא ניתנת לקביעה" : `${fieldDaysStatus.missing} פגישות פיזיות עוד לא ניתנות לקביעה`} (אין להן תאריך מתאים, והשורות שלהן מסומנות באדום). בחרו להן תאריכים, או הפכו אותן לפגישות מרחוק (בתפריט ⋯ שבשורה).
                  </p>
                ))}
            </div>
          )}

          {planMode === "plan" && planReady && ["capacity", "summary"].includes(stepKey) && (
            // Kept on the summary too, so its line there has the result.
            <div className={stepKey === "capacity" ? "" : "hidden"}>
              <CapacityStep meetings={planPayload(planRows, planAnswers, excludedIds)} hoursPerDay={fieldHoursPerDay} calendarTaskId={calendar.taskId}
                schoolIds={planRows.map(r => r.school_id).filter(id => !excludedIds.has(id))}
                acks={capacityAcks} setAcks={setCapacityAcks} onStatus={setCapacityStatus}
                body={{ academic_year: academicYear, start_date: startDate, end_date: endDate, requirement: requirementPayload(), advisor_exclusions: exclusions || {}, round_id: round?.id || null, part_additions: partAdditions, advisor_choices: advisorChoices }} />
              {stepKey === "capacity" && attempted && !capacityStatus.ok && !capacityStatus.loading && (
                <p role="alert" className="mt-3 bg-red-50 text-red-800 rounded-lg px-3 py-2">
                  יש יועצים שחסר להם זמן, או שלא הצלחנו לקרוא את היומן שלהם. סמנו "ידוע לי, להמשיך בכל זאת" בכל שורה כזו, או תקנו בשלבים הקודמים.
                </p>
              )}
            </div>
          )}

          {stepKey === "constraints" && (
            <>
              {planMode === "plan" && planPhysicalIds.length > 0 && (
                <p role="note" className="text-sm bg-amber-50 text-amber-900 rounded-lg px-3 py-2">
                  <span aria-hidden="true">🏫</span> ל-{planPhysicalIds.length} בתי ספר יש בתוכנית פגישה פיזית בתקופת הסבב{round ? "" : " — הם סומנו מראש למטה"}. זו רק הצעה: אפשר להוריד כל סימון. פגישה פיזית מוצעת לבית הספר רק בימי השטח של היועץ.
                </p>
              )}
              <fieldset className="flex flex-col gap-1.5">
                <legend className="text-sm font-medium text-black">האם יש בתי ספר שהפגישה שלהם בסבב היא פיזית (היועץ מגיע לבית הספר)?</legend>
                <div className={`flex gap-2 ${invalid(hasPhysical !== null)}`}>
                  {[[true, "כן"], [false, "לא, כולן מרחוק"]].map(([v, l]) => (
                    <button key={String(v)} type="button" aria-pressed={hasPhysical === v} onClick={() => setHasPhysical(v)} className={pill(hasPhysical === v)}>{l}</button>
                  ))}
                </div>
              </fieldset>
              {hasPhysical && (
                <div className="flex flex-col gap-2.5">
                  <p className="text-sm text-slate-600">
                    סמנו את בתי הספר שהפגישה שלהם פיזית. בתוך הסבב הם יוצגו בנפרד, כדי ליצור להם משימה עם מיקום "פיזי" ובתאריכים שבהם היועץ בשטח.
                  </p>
                  <div className="flex items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2">
                    <span role="status" aria-live="polite" className="text-sm text-slate-800">
                      <b className="text-base text-blue-700">{physicalIdsInRound.length}</b> מתוך {physicalSchools.length} בתי הספר שמתבקשת מהם פגישה בסבב סומנו כפגישה פיזית
                    </span>
                    {physicalIds.length > 0 && (
                      <button type="button" className="text-sm text-slate-600 hover:underline whitespace-nowrap" onClick={() => { setPhysicalIds([]); setShowOnlySelected(false); }}>נקה הכל</button>
                    )}
                  </div>

                  <div className="rounded-lg border border-slate-200">
                    <button type="button" aria-expanded={filterOpen} aria-controls="round-physical-filter" onClick={() => setFilterOpen(o => !o)}
                      className="w-full flex items-center justify-between px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 rounded-lg">
                      <span>סימון לפי סינון (למשל: כל בתי הספר בעיר מסוימת)</span>
                      <span aria-hidden="true">{filterOpen ? "▴" : "▾"}</span>
                    </button>
                    {filterOpen && (
                      <div id="round-physical-filter" className="flex flex-col gap-2 border-t border-slate-200 p-3">
                        <ConditionGroupsEditor groups={physicalGroups} setGroups={setPhysicalGroups} fieldOptions={fieldOptions} meetingTypes={[]}
                          allSchools={allSchools} allowedTypes={["field"]} goalValueContext="audience" />
                        <div role="status" className="text-sm bg-slate-50 rounded-lg px-3 py-2">
                          {!activePhysicalGroups.length ? "בחרו שדה וערך כדי לראות כמה בתי ספר בסבב עונים לסינון."
                            : physicalMatchLoading ? "בודק..."
                            : physicalMatchError ? <span role="alert" className="text-red-600">בדיקת הסינון נכשלה — שנו את הסינון או נסו שוב.</span>
                            : <><b>{physicalMatches?.length || 0}</b> בתי ספר בסבב עונים לסינון{physicalMatchSelected > 0 && ` · ${physicalMatchSelected} מהם כבר מסומנים`}</>}
                        </div>
                        {physicalMatches && !physicalMatchLoading && (
                          <div className="flex flex-wrap items-center gap-2">
                            <button type="button" disabled={!physicalMatches?.length || physicalMatchSelected === physicalMatches.length}
                              onClick={() => setPhysicalIds(prev => Array.from(new Set([...prev, ...physicalMatches.map(s => s.school_id)])))}
                              className="text-sm px-3 py-1.5 rounded-lg bg-blue-600 text-white font-medium hover:bg-blue-700 disabled:opacity-40">
                              סמן את כל ה-{physicalMatches?.length || 0}
                            </button>
                            <button type="button" disabled={!physicalMatchSelected}
                              onClick={() => { const drop = new Set(physicalMatches.map(s => s.school_id)); setPhysicalIds(prev => prev.filter(id => !drop.has(id))); }}
                              className="text-sm px-3 py-1.5 rounded-lg border border-black text-black bg-white hover:bg-slate-50 disabled:opacity-40">
                              בטל סימון מה-{physicalMatches?.length || 0}
                            </button>
                            <button type="button" onClick={() => setPhysicalGroups(EMPTY_PHYSICAL_GROUPS)} className="text-sm text-slate-500 hover:underline mr-auto">נקה סינון</button>
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="flex items-center gap-3">
                    <label htmlFor="round-physical-search" className="sr-only">חיפוש בית ספר</label>
                    <input id="round-physical-search" value={physicalQuery} onChange={e => setPhysicalQuery(e.target.value)} placeholder="חיפוש לפי שם, סמל, עיר או בעלות..."
                      className="flex-1 text-sm border border-slate-300 rounded-lg px-3 py-1.5" />
                    <label className="flex items-center gap-1.5 text-sm text-slate-700 whitespace-nowrap cursor-pointer">
                      <input type="checkbox" checked={showOnlySelected} onChange={e => setShowOnlySelected(e.target.checked)} className="accent-blue-600" />
                      הצג רק מסומנים
                    </label>
                  </div>
                  {physicalMatches && (
                    <p className="text-sm text-slate-500">הרשימה מציגה רק את בתי הספר שעונים לסינון.</p>
                  )}
                  {physPreviewError && (
                    <p role="alert" className="text-sm text-red-600">טעינת היועצים וימי השטח נכשלה, לכן מוצגים כל בתי הספר בסבב.{" "}
                      <button type="button" className="underline" onClick={() => setPhysPreviewRetry(n => n + 1)}>לנסות שוב</button></p>
                  )}
                  {!physPreview && !physPreviewError && <p role="status" aria-label="טוען יועצים וימי שטח" className="text-sm text-slate-500">טוען יועצים וימי שטח...</p>}
                  <RoundPhysicalTable schools={physicalCandidates} idSet={physicalIdSet}
                    onToggle={sid => setPhysicalIds(prev => prev.includes(sid) ? prev.filter(x => x !== sid) : [...prev, sid])}
                    preview={physPreview} visitors={physicalVisitors} onChooseVisitor={chooseVisitor} attempted={attempted}
                    planById={planMode === "plan" ? planById : null} planAnswers={planAnswers} planPhysicalSet={planPhysicalSet} />
                  {physPreview && previewSchools.length > physicalSchools.length && (
                    <p className="text-sm text-slate-600">
                      {previewSchools.length - physicalSchools.length} בתי ספר בסבב לא מופיעים כאן, כי לא מתבקשת מהם פגישה בסבב (למשל: כל היועצים שלהם קובעים לעצמם).
                    </p>
                  )}
                  <p className="text-sm text-slate-600">
                    פגישה פיזית מוצעת לבית הספר רק בימי השטח של היועץ שמגיע. "אין ימי שטח" = עדיין לא נקבעו לו ימים בתאריכי הסבב; אפשר לקבוע אותם אחרי יצירת הסבב, בלוח הסבב ← "ימי שטח".
                  </p>
                  {physicalCandidates.length > 300 && (
                    <p className="text-sm text-slate-500">מוצגים 300 מתוך {physicalCandidates.length} — צמצמו בחיפוש או בסינון. "סמן את כל ה-N" מסמן את כולם, גם את מי שלא מוצג.</p>
                  )}
                  {attempted && !physicalIdsInRound.length &&<p role="alert" className="text-sm text-red-600">יש לסמן לפחות בית ספר אחד, או לבחור "לא".</p>}
                  {attempted && visitorsMissing.length > 0 && <p role="alert" className="text-sm text-red-600">יש לבחור "מי מגיע לשטח" ל-{visitorsMissing.length} בתי ספר (מסומנים באדום בטבלה).</p>}
                </div>
              )}
            </>
          )}

          {stepKey === "summary" && (
            <>
              <p className="text-base text-slate-800">
                {round ? "בדקו לפני ששומרים את השינויים." : <>בדקו לפני שיוצרים את הסבב. <b>שום דבר לא יישלח עכשיו.</b> בקשות לבתי הספר נשלחות רק ממשימה שתיצרו אחר כך.</>}
              </p>
              <ul className="rounded-xl border border-slate-200 bg-white divide-y divide-slate-100">
                {summaryRows.map(row => (
                  <li key={row.id} className="flex items-center justify-between gap-3 px-4 py-3">
                    <span>{row.text}</span>
                    <button type="button" onClick={() => goTo(row.key)} className="text-sm text-blue-700 hover:underline whitespace-nowrap" aria-label={`שינוי: ${STEP_LABELS[row.key]}`}>שינוי</button>
                  </li>
                ))}
              </ul>
            </>
          )}
          {error && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}
        </div>
        </div>

        {conflictsModal}
        {visitorConflicts && (
          <PhysicalVisitorsModal
            schools={visitorConflicts}
            initialVisitors={{ ...(round?.physical_visitors || {}), ...physicalVisitors }}
            onCancel={() => setVisitorConflicts(null)}
            onConfirm={(visitors) => { setVisitorConflicts(null); create(visitors); }}
          />
        )}

        {gcCustomizing && (() => {
          const same = gcCustomizing === "same";
          const name = ids => (ids || []).map(id => orgUsers.find(u => u.id === id)?.full_name || "").filter(Boolean).join(", ");
          return (
            <GefenCurrentCustomizeModal
              title={same ? "גפן+שוטף עם אותו יועץ" : "גפן+שוטף עם יועצים שונים"}
              explain={same ? `בתי ספר שלא תשנו עבורם יקבלו: ${sameSplit === "separate" ? "פגישות נפרדות" : sameSplit === "combined" ? "פגישה משותפת אחת" : "את האפשרות שתבחרו במסך הקודם"} (חוץ ממי שבכרטיס שלו "נקבעות בנפרד").`
                : `בתי ספר שלא תשנו עבורם יקבלו: ${GEFEN_CURRENT_SPLIT_OPTIONS.find(o => o.value === split)?.label || "את האפשרות שתבחרו במסך הקודם"}.`}
              schools={same ? gcSameSchools : gcDiffSchools}
              options={same ? [{ value: "separate", label: "פגישות נפרדות" }, { value: "combined", label: "פגישה משותפת אחת" }] : GEFEN_CURRENT_SPLIT_OPTIONS}
              columns={same
                ? [{ key: "adv", label: "יועץ מלווה", render: s => name(s.advisors?.gefen) },
                   { key: "cg", label: "מתאם פגישות גפן", render: s => s.gc_coordinators?.gefen },
                   { key: "cc", label: "מתאם פגישות שוטף", render: s => s.gc_coordinators?.current }]
                : [{ key: "ag", label: "יועץ מלווה גפן", render: s => name(s.advisors?.gefen) },
                   { key: "ac", label: "יועץ מלווה שוטף", render: s => name(s.advisors?.current) }]}
              defaultOf={gcDefault}
              noteOf={s => (s.gc_separate_card ? 'בכרטיס: "פגישות גפן ושוטף נקבעות בנפרד"' : null)}
              warnOf={same ? (s => (s.gc_coordinators?.differ ? "מתאם שונה לגפן ולשוטף — בפגישה משותפת תצטרכו לבחור למי לשלוח את הבקשה" : null)) : undefined}
              overrides={Object.fromEntries((same ? gcSameSchools : gcDiffSchools).filter(s => customGc[s.school_id]).map(s => [s.school_id, customGc[s.school_id]]))}
              onConfirm={d => {
                const group = new Set((same ? gcSameSchools : gcDiffSchools).map(s => s.school_id));
                setGcBySchool(prev => ({ ...Object.fromEntries(Object.entries(prev).filter(([sid]) => !group.has(sid))), ...d }));
                setGcCustomizing(null);
              }}
              onCancel={() => setGcCustomizing(null)} />
          );
        })()}
        {customizing && (
          <StageScopeCustomizeModal meetingLabel="בסבב הזה" schools={sixYearSchools} defaultScope={stageScope} overrides={customScopes}
            onConfirm={d => {
              setScopeBySchool(prev => ({ ...Object.fromEntries(Object.entries(prev).filter(([sid]) => !sixYearSchools.some(x => x.school_id === sid))), ...d }));
              setCustomizing(false);
            }}
            onCancel={() => setCustomizing(false)} />
        )}
        {leaving && (
          <ScreenDialog title="יש שינויים שלא נשמרו" onClose={() => setLeaving(false)} actions={<>
            <button type="button" className={ghostBtn} onClick={() => setLeaving(false)}>להישאר</button>
            <button type="button" className="px-4 py-2 rounded-xl border border-red-300 text-red-700 bg-white hover:bg-red-50" onClick={onClose}>לצאת בלי לשמור</button>
            {!round && <button type="button" className="btn-blue px-4 py-2" disabled={saving} onClick={async () => { const ok = await saveDraft(); if (ok) onClose(); else setLeaving(false); }}>לשמור ולצאת</button>}
          </>}>
            <p className="text-slate-700">{round ? "אם תצאו עכשיו, השינויים בסבב לא יישמרו." : "לשמור אותם בטיוטה? תוכלו להמשיך ממנה ביום אחר."}</p>
          </ScreenDialog>
        )}
        {draftConflict && (
          <ScreenDialog title="הטיוטה השתנתה בינתיים" onClose={() => setDraftConflict(null)} actions={<>
            <button type="button" className={ghostBtn} onClick={() => setDraftConflict(null)}>ביטול</button>
            <button type="button" className={ghostBtn} disabled={saving} onClick={() => saveDraft(true)}>לשמור את שלי במקומה</button>
            <button type="button" className="btn-blue px-4 py-2" onClick={() => onOpenDraft?.(draftRow.id)}>לפתוח את הגרסה החדשה</button>
          </>}>
            <p className="text-slate-700">
              {draftConflict.updated_by_name || "מישהו אחר"} שמר/ה את הטיוטה הזו אחרי שפתחתם אותה. אפשר לפתוח את הגרסה החדשה (מה ששיניתם לא יישמר), או לשמור את שלכם במקומה.
            </p>
          </ScreenDialog>
        )}

        <footer className="bg-white border-t border-slate-200 px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <button type="button" disabled={step === 1 || saving} onClick={() => { setAttempted(false); setStep(Math.min(step, stepKeys.length) - 1); }} className={`${ghostBtn} text-sm disabled:opacity-40`}>הקודם</button>
          <span role="status" className="text-sm">
            {draftError ? <span className="text-red-600">{draftError}</span>
              : dirty ? <span className="text-amber-800">⚠ יש שינויים שלא נשמרו</span>
              : draftNotice && <span className="text-emerald-700">{draftNotice}</span>}
          </span>
          <div className="flex gap-2">
            {!round && <button type="button" onClick={() => saveDraft()} disabled={saving || !dirty} className={`${ghostBtn} text-sm disabled:opacity-40`}>שמירת טיוטה</button>}
            {stepKey !== "summary" ? (
              <button type="button" onClick={next} className="btn-blue text-sm px-6 py-2">הבא</button>
            ) : (
              <button type="button" onClick={submit} disabled={saving || !allValid} className="btn-blue text-sm px-6 py-2 disabled:opacity-50">
                {saving ? "שומר..." : planMode === "plan" && planLoading ? "טוען..." : round ? "שמור שינויים" : "יצירת הסבב"}
              </button>
            )}
          </div>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
