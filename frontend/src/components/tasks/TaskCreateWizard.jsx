import { marksPerMeeting } from "../rounds/roundsShared";
import { Component, lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import ConditionGroupsEditor, { newConditionGroup, isMeetingRequirementComplete, needsStageScope, BY_SERVICE, GEFEN_CURRENT_SPLIT_OPTIONS, MeetingBookingQuestions, participantSource } from "./ConditionGroupsEditor";
import ParticipantsFallbackNotice from "./ParticipantsFallbackNotice";
import StageScopeCustomizeModal from "./StageScopeCustomizeModal";
import StageScopeSummaryModal from "./StageScopeSummaryModal";
import ScheduleCriteriaModal from "./ScheduleCriteriaModal";
import TaskNameTakenModal, { isTaskNameTaken, taskNameTakenMessage } from "./TaskNameTakenModal";
import OutlookLimitModal from "./OutlookLimitModal";
import TaskContactResolutionModal from "./TaskContactResolutionModal";
import TaskMeetingResolutionModal from "./TaskMeetingResolutionModal";
import SavedAudiencesModal from "./SavedAudiencesModal";
import AdvisorExclusionsEditor from "./AdvisorExclusionsEditor";
import { useRoundSave } from "../rounds/RoundConflictsModal";
import PartExclusionsModal, { partExclusionsSavedNotice } from "../rounds/PartExclusionsModal";
import RoundRequestsTable from "../rounds/RoundRequestsTable";
import { SchoolMultiPickerModal } from "../meetings/SchoolPickerCell";
import { AcademicYearSelector } from "../AcademicYearSelector";
import { DEFAULT_ACADEMIC_YEAR } from "../../constants/academicYears";

// The rich editor (TipTap) is large — loaded only when the message step opens.
const TemplateBodyEditor = lazy(() => import("./TemplateBodyEditor"));

// A tab opened before a deploy can request an editor chunk that no longer exists — keep that
// failure inside the message box instead of unmounting the whole page.
class EditorBoundary extends Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(err) { console.error("TemplateBodyEditor failed:", err); }
  render() {
    if (this.state.failed) {
      return (
        <div role="alert" className="flex items-center justify-between gap-2 text-xs text-red-600 border border-red-200 bg-red-50 rounded-lg px-3 py-2">
          <span>טעינת עורך ההודעה נכשלה — יש לרענן את הדף</span>
          <button type="button" onClick={() => window.location.reload()}
                  className="shrink-0 rounded-md bg-red-600 text-white font-semibold px-2 py-1 hover:bg-red-700">
            רענן
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
import {
  RECIPIENT_ROLE_OPTIONS, CHANNEL_OPTIONS, describeCondition, stageScopeLabel, MEETING_SERVICE_TYPE_LABELS,
} from "./taskShared";

// Built-in starting point for the common "missing meeting" task pattern — auto-suggested
// (never forced) when the message step opens with an empty subject/body and the task looks
// like a "אין פגישה" scenario. {booking_link} is filled server-side per school at send time
// (see tasks_router._plain_booking_link), reusing the same unique-scheduling-link machinery
// the existing "סוכן ניהול" AI agent already sends.
const BUILT_IN_TEMPLATE = {
  id: "__builtin_booking",
  name: "ברירת מחדל — קביעת פגישות",
  subject: "קביעת פגישה - {school_name}",
  body_template: "שלום,\n\nלבית הספר {school_name} טרם נקבעה פגישה. נשמח שתקבעו מועד בקישור הבא:\n{booking_link}\n\nתודה!",
};

// Round-12 — for the dedicated "קביעת פגישות" task track specifically (structured meeting
// requirements, not just a negated meeting filter), the default text matches exactly what
// _queue_messages_for_schools actually renders (see backend/routers/tasks_router.py):
// {meetings_list} is substituted server-side with the same per-range date/duration/participants
// block "תיאום ישיר" already sends. Editing this text is no longer silently discarded — every
// word here is genuinely what gets sent.
const MEETING_TASK_BUILT_IN_TEMPLATE = {
  id: "__builtin_meeting_task",
  name: "ברירת מחדל — קביעת פגישות",
  subject: "קביעת פגישה - {school_name}",
  body_template: "היי {recipient_name},\n\nלבית הספר {school_name} מבוקש לתאם עם {advisor_names} את הפגישות הבאות. נשמח שתקבעו מועד לכל אחת מהן בקישור המצורף — תוכלו לבחור זמן פנוי ביומן ישירות:\n\n{meetings_list}\n\n{booking_link}\n\nתודה!",
};

// Per-phase title shown in the wizard header (replaces the old constant "יצירת משימה"/"יצירת
// משימת קביעת פגישות" — a title describing what THIS screen actually does is more useful once
// there are several distinctly-purposed steps).
// "צור משימה לסבב" asks about every school of the round at once — its own wording of the questions.
const ROUND_TASK_QUESTION_LABELS = {
  participants: "מי המשתתפים בפגישות מצד בתי הספר?",
  timeRange: "האם לאפשר לבתי הספר לחפש טווח שעות אחר לשעת הפגישה במקום השעה הפנויה המוקדמת ביותר?",
  minWindow: "מהו מרווח הזמן המינימלי שצריך להשאיר בין פגישות שלא צמודות אחת לשניה?",
  minWindowNote: "בחרו ב\"אוטומטי\" כדי שהמערכת תחליט לבד, בכל יום ולכל יועץ, כמה זמן לשמור — לפי הפגישה הארוכה ביותר שעוד מחכה להיקבע אצלו. כך לא נשארים ביומן חורים קטנים שאי אפשר לנצל.",
};

const PHASE_TITLES = {
  audience: "סינון בתי ספר",
  meeting_audience: "סינון בתי ספר",
  success: "בחירת מדד הצלחה",
  message: "תוכן ההודעה",
  review: "סיכום ואישור",
};

// Default audience-filter pair every field-filter group starts with — mirrors
// PersonTaskCreateWizard.jsx's ADVISOR_DEFAULT_CONDITIONS, except here only client_status is
// mandatory (passed via ConditionGroupsEditor's nonRemovableFields): service_type is just a
// convenience pre-fill most tasks end up wanting, left fully removable.
const SCHOOL_DEFAULT_CONDITIONS = [
  { type: "field", field: "client_status", op: "eq", value: "active" },
  { type: "field", field: "service_type", op: "eq", value: "" },
];

// The audience preview is a quick sanity-check list, not something anyone scrolls through — so
// it renders at most this many rows and then a "…ועוד N" line, keeping a wide (unfiltered)
// match from re-rendering thousands of <li>s on every debounced filter change. The true total
// is always shown separately from preview.count.
const PREVIEW_SCHOOL_LIMIT = 200;

// Short badge-friendly labels for {recipient_name} — mirrors RECIPIENT_ROLE_OPTIONS' own labels
// (taskShared.js) but trimmed (no "(לפי הגדרת בית הספר)" parenthetical) to fit a compact chip.
const RECIPIENT_BADGE_LABELS = {
  meeting_coordinator: "מתאם/ת הפגישות",
  principal: "מנהל/ת",
  secretary: "מנהלנ/ית",
  finance_contact: "אחראי/ת כספים",
};

// Which {placeholder} merge-tags are relevant for this specific task, mirroring exactly which
// ones tasks_router.py's _apply_template actually substitutes for it (see that function's own
// conditions) — a tag never shown here would just sit as literal "{...}" text if someone typed
// it by hand, so keeping this list in lockstep with the backend matters. meetings_list/
// booking_link are the ones that actually deliver the scheduling link to the school, so they're
// "critical" — TemplateBodyEditor never lets them be removed from the message body.
function buildMessageBadges({ isMeetingTask, looksLikeMissingMeetingTask, recipientRole }) {
  const badges = [
    { key: "school_name", label: "שם בית ספר" },
    { key: "recipient_name", label: `שם ${RECIPIENT_BADGE_LABELS[recipientRole] || "הנמען/ת"}` },
  ];
  if (isMeetingTask) badges.push({ key: "advisor_names", label: "שם/שמות היועץ המלווה" });
  if (looksLikeMissingMeetingTask) badges.push({ key: "booking_link", label: "קישור לקביעת פגישה", critical: true });
  if (isMeetingTask) badges.push({ key: "meetings_list", label: "רשימת הפגישות המבוקשות", critical: true });
  return badges;
}

// The schools a task will send to, each with "הסר מהמשימה", and below them the removed ones with
// "החזר למשימה" — removed schools go to the server as excluded_school_ids (kept on the task, so a
// scheduled task leaves them out too). rows/removed: [{school_id, label, detail?}]; onCustomize
// (a round's task) opens the round's "התאמת פגישות" for the school. Each list has its own search;
// globalQuery (the search next to "נמצאו X") filters both.
function matchesQuery(row, query) {
  const q = query.trim().toLowerCase();
  return !q || `${row.label} ${row.detail || ""}`.toLowerCase().includes(q);
}

function AudienceSearch({ id, label, value, onChange }) {
  return (
    <>
      <label htmlFor={id} className="sr-only">{label}</label>
      {/* Esc clears the search instead of closing the whole wizard (useFocusTrap) — only while it has text. */}
      <input id={id} type="search" value={value} onChange={e => onChange(e.target.value)} placeholder="חיפוש לפי שם או סמל מוסד…"
        onKeyDown={e => { if (e.key === "Escape" && value) { e.stopPropagation(); e.preventDefault(); onChange(""); } }}
        className="text-xs border border-slate-300 bg-white rounded-lg px-2 py-1 w-52 max-w-full outline-none focus:border-blue-400" />
    </>
  );
}

function AudienceEditList({ title, rows, removed, onRemove, onRestore, onCustomize, globalQuery = "", idPrefix, removedNote }) {
  const [includedQuery, setIncludedQuery] = useState("");
  const [removedQuery, setRemovedQuery] = useState("");
  const section = (heading, list, query, setQuery, isRemoved) => {
    const filtered = list.filter(r => matchesQuery(r, globalQuery) && matchesQuery(r, query));
    const shown = filtered.slice(0, PREVIEW_SCHOOL_LIMIT);
    const extra = filtered.length - shown.length;
    const action = isRemoved ? onRestore : onRemove;
    const actionLabel = isRemoved ? "החזר למשימה" : "הסר מהמשימה";
    return (
      <div>
        <div className="flex items-center justify-between gap-2 flex-wrap mb-1">
          <p className="text-sm font-semibold text-slate-800">{heading}</p>
          {list.length > 0 && (
            <AudienceSearch id={`${idPrefix}-${isRemoved ? "removed" : "included"}-search`}
              label={isRemoved ? "חיפוש בבתי הספר שהוסרו מהמשימה" : "חיפוש בבתי הספר במשימה"} value={query} onChange={setQuery} />
          )}
        </div>
        {isRemoved && removedNote && <p className="text-xs text-slate-600 mb-1">{removedNote}</p>}
        {list.length > 0 && (
          <div className={`border border-slate-200 rounded-xl overflow-y-auto ${isRemoved ? "bg-slate-50 max-h-40" : "bg-white max-h-56"}`}>
            <table className="w-full text-xs">
              <tbody className="divide-y divide-slate-100">
                {shown.map(r => (
                  <tr key={r.school_id}>
                    <td className="px-2.5 py-1.5 text-slate-800">
                      {r.label}
                      {r.detail && <span className="block text-[11px] text-slate-500">{r.detail}</span>}
                    </td>
                    <td className="px-2.5 py-1.5 text-left whitespace-nowrap align-top">
                      {onCustomize && (
                        <button type="button" onClick={() => onCustomize(r.school_id)} className="text-blue-700 hover:underline ml-3">התאמת פגישות</button>
                      )}
                      <button type="button" onClick={() => action(r.school_id)} aria-label={`${actionLabel}: ${r.label}`}
                        className={isRemoved ? "text-blue-700 hover:underline" : "text-red-600 hover:underline"}>{actionLabel}</button>
                    </td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr><td className="px-2.5 py-2 text-slate-400">אין בתי ספר שמתאימים לחיפוש</td></tr>
                )}
              </tbody>
            </table>
            {extra > 0 && <p className="px-2.5 py-1.5 text-xs text-slate-400 italic">…ועוד {extra} בתי ספר (הרשימה נחתכה לתצוגה — אפשר לחפש)</p>}
          </div>
        )}
      </div>
    );
  };
  return (
    <div className="flex flex-col gap-2 mt-1">
      {section(title, rows, includedQuery, setIncludedQuery, false)}
      {removed.length > 0 && section(`בתי ספר שהוסרו מהמשימה (${removed.length})`, removed, removedQuery, setRemovedQuery, true)}
    </div>
  );
}

function schoolLabel(s) {
  return [s.school_name, s.authority, s.symbol].filter(Boolean).join(" - ");
}

// Round-2 redesign: two parallel wizard tracks sharing the message-config/review steps.
// "קביעת פגישות" (isMeetingTask) — 4 steps, success is always "a meeting got booked", no
// separate success-definition step. "תקשורת כללית" — 5 steps, adds the "מה נחשב הצלחה?" step
// since success can't always be auto-derived from the audience filter (see plan's two
// motivating examples — a plain "send to whoever already has a meeting" broadcast where
// success is just the send itself, vs. a filtered audience whose success condition is
// unrelated to the filter). useFocusTrap + role="dialog" per CLAUDE.md accessibility checklist.
// roundContext (a task created from a "סבב פגישות" dashboard, components/rounds/RoundDashboard):
// {round, schoolIds, physical, requireAdditional} — the audience is those schools, and the meeting
// card starts from the round's requirement and dates. The backend narrows the audience to the
// round's schools whatever is sent (tasks_router.create_task).
// "יועצים שקובעים לעצמם" lists compared regardless of key/part order.
function exclusionsKey(exclusions) {
  return JSON.stringify(Object.entries(exclusions || {})
    .filter(([, parts]) => parts?.length)
    .map(([id, parts]) => [id, [...parts].sort()])
    .sort(([a], [b]) => a.localeCompare(b)));
}

function roundMeetingGroup(roundContext) {
  const group = newConditionGroup(["meeting"]);
  const base = group.conditions[0];
  const { round, physical, requireAdditional } = roundContext;
  const req = round.requirement || {};
  return {
    ...group,
    conditions: [{
      ...base,
      meeting_service_type: req.meeting_service_type || "",
      gefen_current_split: req.gefen_current_split || null,
      stage_scope: req.stage_scope || null,
      stage_scope_by_school: req.stage_scope_by_school || null,
      meeting_type: physical ? "physical" : "remote",
      // Physical meetings of a round are offered on each advisor's field days (RoundFieldDays).
      use_field_days: !!physical,
      // "צור משימה לסבב": nothing more to ask — a round "לפי תוכנית" counts its own meetings
      // (the server turns this off for it anyway); a fixed-count round passes requireAdditional.
      require_additional_meeting: requireAdditional ? true : (roundContext.wholeRound ? false : null),
      // The round's own dates, so a meeting held earlier in the round still counts for the task;
      // the booking page never offers a day that's already gone.
      date_segments: [{ ...base.date_segments[0], date_from: round.start_date, date_to: round.end_date }],
    }],
  };
}

export default function TaskCreateWizard({ isMeetingTask, initialAcademicYear, onClose, onCreated, roundContext = null }) {
  const [academicYear, setAcademicYear] = useState(initialAcademicYear || DEFAULT_ACADEMIC_YEAR);
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  // One id per opening of the wizard: clicking "create" again after a timeout returns the task
  // the first click already created, instead of creating a second one.
  const clientRequestId = useRef(crypto.randomUUID());
  const PHASES = isMeetingTask
    ? ["meeting_audience", "message", "review"]
    : ["audience", "success", "message", "review"];
  const [step, setStep] = useState(1);
  const phase = PHASES[step - 1];

  // A round's task can't have the name of another task of the round (the server refuses it too):
  // the round's own name is suggested only while it's free.
  const [serverTakenNames, setServerTakenNames] = useState([]);
  const [name, setName] = useState(() => {
    if (!roundContext) return "";
    // A later task of the round (cancelled meetings, schools added since) gets "(2)", "(3)"…
    const base = `${roundContext.round.name}${roundContext.physical ? " — פיזי" : ""}`;
    const taken = new Set(roundContext.taskNames || []);
    for (let n = 1; n <= 20; n += 1) {
      const suggested = n === 1 ? base : `${base} (${n})`;
      if (!taken.has(suggested.trim())) return suggested;
    }
    return "";
  });
  const nameSet = name.trim().length > 0;
  const nameTaken = !!roundContext && (!!roundContext.taskNames?.includes(name.trim()) || serverTakenNames.includes(name.trim()));
  const [nameTakenAttempted, setNameTakenAttempted] = useState(false); // the field's error shows after a blocked attempt
  const [showNameTakenModal, setShowNameTakenModal] = useState(false);
  const showNameTakenError = nameTaken && nameTakenAttempted;
  const [scheduledFor, setScheduledFor] = useState(""); // datetime-local string, empty = evaluate now
  const [showScheduleModal, setShowScheduleModal] = useState(false);

  // Shared audience-mode state — used by BOTH tracks' unified audience step (general track's
  // field-filter conditions live in `groups` below, meeting track's in `fieldGroups` — kept
  // separate since the meeting track also has meetingRequirementGroups; manual selection
  // (manualSchoolIds) is shared as-is since there's only ever one "which schools" answer).
  // fieldGroups is pre-filled with "סטטוס לקוח = פעיל" + "סוג שירות" (see
  // SCHOOL_DEFAULT_CONDITIONS) since the vast majority of meeting-scheduling tasks target
  // active clients and specify a service type; client_status is mandatory (non-removable),
  // service_type is just a convenience default the manager can still change/remove.
  const [audienceMode, setAudienceMode] = useState(roundContext?.schoolIds?.length ? "manual" : "filter"); // "filter" | "manual"
  const [fieldGroups, setFieldGroups] = useState([
    { conditions: SCHOOL_DEFAULT_CONDITIONS.map(c => ({ ...c })) },
  ]);
  const [manualSchoolIds, setManualSchoolIds] = useState(roundContext?.schoolIds || []);
  const [showSchoolPicker, setShowSchoolPicker] = useState(false);
  // A meeting task can require SEVERAL distinct meetings, each with its own conditions (e.g.
  // "needs a גפן meeting AND a שוטף meeting") — same {groups:[{conditions:[...]}]} shape
  // ConditionGroupsEditor already expects, constrained to a single implied AND group
  // (hideGroupChrome) since all listed meetings are mandatory, not alternatives.
  const [meetingRequirementGroups, setMeetingRequirementGroups] = useState(() => [roundContext ? roundMeetingGroup(roundContext) : newConditionGroup(["meeting"])]);
  // Set once the manager tries to leave this step with an incomplete "פגישה" card — reveals
  // the inline alert + red-bordered fields in ConditionGroupsEditor.
  const [meetingReqAttempted, setMeetingReqAttempted] = useState(false);

  // General-path audience + success state — same default pre-fill as the meeting track's
  // fieldGroups (see above): client_status is mandatory, service_type is a removable convenience
  // default.
  const [groups, setGroups] = useState([
    { conditions: SCHOOL_DEFAULT_CONDITIONS.map(c => ({ ...c })) },
  ]);
  const [audiences, setAudiences] = useState([]);
  const [selectedAudienceId, setSelectedAudienceId] = useState("");
  const [showSaveAudience, setShowSaveAudience] = useState(false);
  const [newAudienceName, setNewAudienceName] = useState("");
  const [savingAudience, setSavingAudience] = useState(false);
  const [audienceSaveError, setAudienceSaveError] = useState(null);
  // The saved-audience picker lives in one shared modal (not per-phase inline) — when opened
  // from either the meeting-path field filter or the general audience step, this remembers
  // which state setter/"blank" value that phase's picker instance was opened from.
  const [showSavedAudiencesModal, setShowSavedAudiencesModal] = useState(false);
  const [audienceModalTarget, setAudienceModalTarget] = useState(null); // {setTargetGroups, emptyGroups}
  // Set by "ערוך" in the saved-audiences modal — while set, the save widget PATCHes this
  // audience instead of creating a new one.
  const [editingAudienceId, setEditingAudienceId] = useState(null);
  // No default — the manager must actively choose, per the same reasoning as the audience
  // step never pre-selecting a filter (avoids accidentally shipping a meaningless default).
  const [successMode, setSuccessMode] = useState(""); // "" | "custom" | "none"
  const [successGroups, setSuccessGroups] = useState([newConditionGroup()]);

  // Shared: field/meeting-type options, channel, message config
  const [fieldOptions, setFieldOptions] = useState([]);
  // goal/control_letter conditions need extra pickers (division/budget/goal) beyond the plain
  // field list — see ConditionGroupsEditor's "goal"/"control_letter" render branches.
  const [goalOptions, setGoalOptions] = useState([]);
  const [divisionOptions, setDivisionOptions] = useState([]);
  const [budgetNameOptions, setBudgetNameOptions] = useState([]);
  const [controlLetterFields, setControlLetterFields] = useState([]);
  const [goalValueOptions, setGoalValueOptions] = useState([]);
  const [meetingTypes, setMeetingTypes] = useState([]);
  // Full school list — used only to build autocomplete suggestions for free-text field
  // conditions (ConditionGroupsEditor's TypeaheadValueInput), same source DashboardPage's own
  // filters already use (GET /schools/, role-scoped).
  const [allSchools, setAllSchools] = useState([]);
  const [channelAvailability, setChannelAvailability] = useState({ email_outlook: false, whatsapp_twilio: false });
  const [recipientRole, setRecipientRole] = useState("meeting_coordinator");
  const [channel, setChannel] = useState("email_resend");
  const [subject, setSubject] = useState("");
  const [bodyTemplate, setBodyTemplate] = useState("");
  // The same body with its formatting ("" = plain only). Kept next to bodyTemplate so the
  // formatting survives going back and forth between steps, templates and the saved task.
  const [bodyHtml, setBodyHtml] = useState("");
  const [attachments, setAttachments] = useState([]); // [{storageKey, filename}] — already uploaded, see handleAttachmentUpload
  const [uploading, setUploading] = useState(false);
  const [templates, setTemplates] = useState([]);
  const [selectedTemplateId, setSelectedTemplateId] = useState("");
  const [showSaveTemplate, setShowSaveTemplate] = useState(false);
  const [newTemplateName, setNewTemplateName] = useState("");
  const [savingTemplate, setSavingTemplate] = useState(false);

  // Preview + creation flow
  const [preview, setPreview] = useState(null); // {count, schools}
  const [previewLoading, setPreviewLoading] = useState(false);
  const [stageScopeCustomizeTarget, setStageScopeCustomizeTarget] = useState(null); // {gi, ci}
  const [showStageScopeSummary, setShowStageScopeSummary] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [previewAttempt, setPreviewAttempt] = useState(0); // bumped by the failure alert's "נסה שוב"
  const sixYearSchools = useMemo(() => (preview?.schools || []).filter(s => s.stage === "sheshshnati"), [preview]);
  // A scheduled task re-evaluates its audience at send time, so a six-year school can join later
  // and needs the regular button's answer as its default, even if none matches today.
  const asksStageScope = sixYearSchools.length > 0 || !!scheduledFor;

  function meetingCardLabel(ci, cond) {
    const typeLabel = cond.meeting_service_type === BY_SERVICE ? "לפי סוג שירות" : MEETING_SERVICE_TYPE_LABELS[cond.meeting_service_type];
    return `פגישה ${ci + 1}${typeLabel ? ` (${typeLabel})` : ""}`;
  }
  // Only schools still in the audience count: overrides for a school that left stay in state in
  // case it returns, but they are not shown, summarized or sent.
  function countStageScopeOverrides(cond) {
    const overrides = cond.stage_scope_by_school || {};
    return sixYearSchools.filter(s => overrides[s.school_id]).length;
  }
  // The meeting cards that actually ask the division question for the current audience.
  const stageScopeCards = !asksStageScope ? [] : meetingRequirementGroups.flatMap(g =>
    g.conditions.flatMap((cond, ci) => (needsStageScope(cond) ? [{ cond, label: meetingCardLabel(ci, cond) }] : [])),
  );
  // "לפי סוג שירות" cards, for the summary's answer to the גפן+שוטף question.
  const byServiceCards = meetingRequirementGroups.flatMap(g =>
    g.conditions.flatMap((cond, ci) => (cond.meeting_service_type === BY_SERVICE ? [{ cond, label: meetingCardLabel(ci, cond) }] : [])),
  );
  // What a card sends for the division question. A card that doesn't ask it (e.g. switched to
  // "שוטף") drops any earlier answer, so it can't split or scope the meeting. A scheduled task
  // keeps overrides for schools outside today's audience, since it re-evaluates at send time.
  function stageScopePayload(cond) {
    if (!needsStageScope(cond)) return { stage_scope: null, stage_scope_by_school: null };
    const overrides = cond.stage_scope_by_school || {};
    const kept = scheduledFor && sixYearSchools.length > 0
      ? overrides
      : Object.fromEntries(sixYearSchools.filter(s => overrides[s.school_id]).map(s => [s.school_id, overrides[s.school_id]]));
    return { stage_scope: cond.stage_scope || null, stage_scope_by_school: Object.keys(kept).length ? kept : null };
  }
  const [showPreviewList, setShowPreviewList] = useState(true);
  // A task in a "סבב פגישות": whatever the filter, only the round's schools that still need a
  // request get one — those already booked are left out, and so are those holding a live request
  // from another task of the round unless "שלח גם להם" (the server enforces the same rule).
  const [roundState, setRoundState] = useState(null); // {bySchool: {id: row}, taskNames} | {failed: true}
  // "צור משימה לסבב" (roundContext.wholeRound): the meetings and schools come from the round — the
  // first step only lists what each school will be asked and the questions the round didn't
  // answer. "עריכה מלאה" goes back to the regular step (same state).
  const [fullEdit, setFullEdit] = useState(false);
  const wholeRound = !!roundContext?.wholeRound && !fullEdit;
  const [includeOpenRequests, setIncludeOpenRequests] = useState(!!roundContext?.includeOpenRequests);
  // "יועצים שקובעים לעצמם" — a round's task starts with the round's list, any other with the
  // org's default (undefined until AdvisorExclusionsEditor loads it).
  const [advisorExclusions, setAdvisorExclusions] = useState(roundContext ? (roundContext.round.advisor_exclusions || {}) : undefined);
  const [selfScheduledNotice, setSelfScheduledNotice] = useState(null); // [{school_id, school_name}] before creating
  // "לפי המשתתפים הקבועים בכרטיס": the meetings check's participants_fallback, shown before creating.
  const [participantsFallbackNotice, setParticipantsFallbackNotice] = useState(null);
  // A round's task whose list differs from the round's: the round would keep counting the excluded
  // advisor's meetings as missing ("טרם טופלו"), so creating the task offers to update the round too.
  const roundExclusionsDiffer = !!roundContext && isMeetingTask && advisorExclusions !== undefined
    && exclusionsKey(advisorExclusions) !== exclusionsKey(roundContext.round.advisor_exclusions);
  const [syncRoundExclusions, setSyncRoundExclusions] = useState(true);
  // A task never asks beyond its round (also enforced by the server — round_conflicts.task_problems).
  const roundProblems = useMemo(() => {
    if (!roundContext || !isMeetingTask) return [];
    const { round } = roundContext;
    const out = new Set();
    const roundType = round.requirement?.meeting_service_type;
    const partsOf = t => (t === "gefen_current" ? ["gefen", "current"] : t ? [t] : []);
    for (const c of meetingRequirementGroups.flatMap(g => g.conditions)) {
      for (const s of c.date_segments || []) {
        if ((s.date_from && s.date_from < round.start_date) || (s.date_to && s.date_to > round.end_date)) out.add("תאריכי הפגישה חורגים מתאריכי הסבב");
      }
      const t = c.meeting_service_type;
      if (t && roundType !== BY_SERVICE && (t === BY_SERVICE || partsOf(t).some(p => !partsOf(roundType).includes(p)))) out.add("סוג הפגישה אינו נכלל בסבב");
      const roundScope = round.requirement?.stage_scope;
      const roundBy = round.requirement?.stage_scope_by_school || {};
      const own = c.stage_scope_by_school || {};
      const beyond = (r, mine) => ["tichon", "chativa"].includes(r) && mine && mine !== r;
      if (t !== "current" && (beyond(roundScope, c.stage_scope)
        || Object.keys(own).some(sid => beyond(roundBy[sid] || roundScope, own[sid])))) out.add("החטיבה שנבחרה אינה נכללת בסבב");
    }
    if (advisorExclusions !== undefined && !syncRoundExclusions) {
      const has = (id, t) => (advisorExclusions[id] || []).includes("all") || (advisorExclusions[id] || []).includes(t);
      const missing = Object.entries(round.advisor_exclusions || {}).some(([id, types]) =>
        (types.includes("all") ? ["gefen", "current", "district", "takuma"] : types).some(t => !has(id, t)));
      if (missing) out.add('המשימה מבקשת פגישות של יועצים שהסבב מגדיר כ"קובעים לעצמם" — סמנו "עדכן גם ברשימת הסבב" או החזירו אותם לרשימה');
    }
    return [...out];
  }, [roundContext, isMeetingTask, meetingRequirementGroups, advisorExclusions, syncRoundExclusions]);
  function loadRoundState() {
    axios.get(`/rounds/${roundContext.round.id}`)
      .then(r => setRoundState({
        bySchool: Object.fromEntries((r.data.schools || []).map(x => [x.school_id, x])),
        taskNames: Object.fromEntries((r.data.tasks || []).map(t => [t.id, t.name])),
        names: r.data.advisor_names || {},
      }))
      .catch(() => setRoundState(prev => prev?.bySchool ? prev : { failed: true }));
  }
  useEffect(() => {
    if (roundContext) loadRoundState();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // "הסר מהמשימה" — schools the manager took out of this task's audience (sent as excluded_school_ids).
  const [removedIds, setRemovedIds] = useState(() => new Set());
  const removeSchool = id => setRemovedIds(prev => new Set(prev).add(id));
  const restoreSchool = id => setRemovedIds(prev => { const n = new Set(prev); n.delete(id); return n; });
  const [partsSchoolId, setPartsSchoolId] = useState(null); // the round's "התאמת פגישות" window
  const [partsNotice, setPartsNotice] = useState("");
  const [audienceQuery, setAudienceQuery] = useState(""); // the search next to "נמצאו X" — both lists
  // Whether this task's meetings are in person — a school the round marks physical shouldn't get
  // a remote request through a broad filter, and the other way round (skipped by default).
  const taskIsPhysical = meetingRequirementGroups.some(g => g.conditions.some(c => c.use_field_days || c.meeting_type === "physical"));
  const [skipLocationMismatch, setSkipLocationMismatch] = useState(true);
  const roundSplit = useMemo(() => {
    if (!roundContext || !roundState?.bySchool || !preview) return null;
    const physical = new Set(roundContext.round.physical_school_ids || []);
    const out = { outside: [], booked: [], notNeeded: [], noPlan: [], self: [], advisorPending: [], open: [], mismatch: [], send: [] };
    // The round's own status reflects the round's exclusions — valid here only while the task keeps them.
    const sameExclusions = exclusionsKey(advisorExclusions) === exclusionsKey(roundContext.round.advisor_exclusions);
    for (const s of preview.schools || []) {
      const row = roundState.bySchool[s.school_id];
      if (!row) out.outside.push(s);
      else if (["done", "booked"].includes(row.status)) out.booked.push(row);
      // A round "לפי תוכנית": nothing asked of it in this round / no numbers yet (fill them in the round first).
      else if (row.status === "not_needed") out.notNeeded.push(row);
      else if (row.problem === "missing_plan") out.noPlan.push(row);
      else if (sameExclusions && row.status === "self_scheduled") out.self.push(row);
      // Its missing meetings wait for an accompanying advisor ("טרם הוגדר") — no link can be sent.
      else if (row.status === "advisor_pending") out.advisorPending.push(row);
      // Same rule as the server (meeting_rounds.open_request_school_ids): any live request.
      else if (row.request?.open) out.open.push(row);
      // Where its MISSING meetings are held (meeting_rounds.school_status location_need): a school
      // marked physical whose visiting advisor already booked needs only a remote meeting now.
      else if (!marksPerMeeting(roundContext.round) && (row.location_need ? row.location_need === "physical" : physical.has(row.school_id)) !== taskIsPhysical) out.mismatch.push(row);
      else out.send.push(row);
    }
    return out;
  }, [roundContext, roundState, preview, taskIsPhysical, advisorExclusions]);
  const roundCandidates = roundSplit
    ? [...roundSplit.send, ...(includeOpenRequests ? roundSplit.open : []), ...(skipLocationMismatch ? [] : roundSplit.mismatch)]
    : [];
  const roundSendRows = roundCandidates.filter(x => !removedIds.has(x.school_id));
  const roundRemovedRows = roundCandidates.filter(x => removedIds.has(x.school_id));
  const roundSendIds = roundSendRows.map(x => x.school_id);
  const roundSkipIds = roundSplit
    ? [...roundSplit.booked, ...roundSplit.notNeeded, ...roundSplit.noPlan, ...roundSplit.self, ...roundSplit.advisorPending, ...(includeOpenRequests ? [] : roundSplit.open), ...(skipLocationMismatch ? roundSplit.mismatch : []), ...roundRemovedRows].map(x => x.school_id)
    : [];
  // What a round's school will be asked: its missing meetings, their advisors and where.
  function roundRowDetail(row) {
    const names = roundState?.names || {};
    return (row.parts || []).filter(p => p.booked < p.required).map(p =>
      `${MEETING_SERVICE_TYPE_LABELS[p.type] || p.type}${p.advisor_ids.length ? ` — ${p.advisor_ids.map(a => names[a]).filter(Boolean).join(", ")}` : ""}${p.physical ? " · פיזית" : " · מרחוק"}`,
    ).join(" | ");
  }
  // "נמצאו X בתי ספר תואמים" with the search over both lists. Outside a round the editable list is
  // right under it; in a round it is the "בתי ספר במשימה" box below (only those that really get a
  // request), so the plain match list isn't repeated.
  function renderPreviewBox() {
    const removedCount = preview?.schools ? preview.schools.filter(x => removedIds.has(x.school_id)).length : 0;
    const hasList = roundContext ? roundCandidates.length > 0 : showPreviewList && preview?.schools?.length > 0;
    return (
      <div className="text-sm bg-slate-50 rounded-lg px-3 py-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <span role="status">
            {previewLoading ? "בודק כמות בתי ספר תואמים..." : preview
              ? <>נמצאו <b>{preview.count}</b> בתי ספר תואמים.</>
              : "הגדר קריטריון סינון או בחר בתי ספר כדי לראות תצוגה מקדימה."}
          </span>
          <div className="flex items-center gap-2">
            {hasList && <AudienceSearch id="audience-search-all" label="חיפוש בכל רשימות בתי הספר" value={audienceQuery} onChange={setAudienceQuery} />}
            {!roundContext && preview?.count > 0 && (
              <button type="button" onClick={() => setShowPreviewList(v => !v)} className="text-xs text-blue-700 hover:underline whitespace-nowrap shrink-0">
                {showPreviewList ? "סגור רשימה" : "הצג רשימה"}
              </button>
            )}
          </div>
        </div>
        {!roundContext && showPreviewList && preview?.schools?.length > 0 && (
          <AudienceEditList
            title={`בתי ספר במשימה (${preview.schools.length - removedCount})`}
            rows={preview.schools.filter(x => !removedIds.has(x.school_id)).map(x => ({ school_id: x.school_id, label: schoolLabel(x) }))}
            removed={preview.schools.filter(x => removedIds.has(x.school_id)).map(x => ({ school_id: x.school_id, label: schoolLabel(x) }))}
            onRemove={removeSchool} onRestore={restoreSchool} globalQuery={audienceQuery} idPrefix="audience"
          />
        )}
      </div>
    );
  }

  // The pre-send checks cover exactly the schools that will get a request.
  function checkAudiencePayload() {
    if (roundContext && roundSplit) return { criteria: { groups: [] }, manual_school_ids: roundSendIds };
    if (removedIds.size && preview?.schools) {
      return { criteria: { groups: [] }, manual_school_ids: preview.schools.map(x => x.school_id).filter(id => !removedIds.has(id)) };
    }
    return audiencePayload();
  }
  const [submitting, setSubmitting] = useState(false);
  const [switchingChannel, setSwitchingChannel] = useState(false);
  const [checkingContacts, setCheckingContacts] = useState(false);
  const [showContactModal, setShowContactModal] = useState(false);
  const [outlookLimitWarning, setOutlookLimitWarning] = useState(null);
  const [error, setError] = useState(null);

  // Round-5: "אילו פגישות צריך לקבוע?" pre-creation check (missing advisor/participant) — runs
  // after the contact-resolution flow, before the actual POST /tasks/.
  const [orgUsers, setOrgUsers] = useState([]);
  const [checkingMeetings, setCheckingMeetings] = useState(false);
  const [showMeetingResolutionModal, setShowMeetingResolutionModal] = useState(false);
  const [excludedSchoolIds, setExcludedSchoolIds] = useState([]);
  const [meetingOverrides, setMeetingOverrides] = useState(null);

  useEffect(() => {
    axios.get("/tasks/field-options").then(r => {
      setFieldOptions(r.data?.fields || []);
      setMeetingTypes(r.data?.meeting_types || []);
      setGoalOptions(r.data?.goal_options || []);
      setDivisionOptions(r.data?.division_options || []);
      setBudgetNameOptions(r.data?.budget_name_options || []);
      setControlLetterFields(r.data?.control_letter_fields || []);
      setGoalValueOptions(r.data?.goal_value_options || []);
    }).catch(() => {});
    // Round 13 — one retry here specifically (unlike the other best-effort fetches on this page):
    // a transient failure otherwise silently leaves both channels stuck at their "not connected"
    // default for the whole lifetime of this wizard instance, misleading the manager into
    // thinking a genuinely connected channel (e.g. Outlook) is unavailable.
    axios.get("/tasks/channel-availability")
      .catch(() => axios.get("/tasks/channel-availability"))
      .then(r => {
        setChannelAvailability({
          email_outlook: !!r.data?.email_outlook,
          whatsapp_twilio: !!r.data?.whatsapp_twilio,
        });
      }).catch(() => {});
    axios.get("/tasks/templates").then(r => setTemplates(r.data || [])).catch(() => {});
    axios.get("/schools/", { params: { scope: "admin" } }).then(r => setAllSchools(r.data || [])).catch(() => {});
    axios.get("/schools/users/all").then(r => setOrgUsers(r.data || [])).catch(() => {});
    axios.get("/tasks/audiences").then(r => setAudiences(r.data || [])).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function audiencePayload() {
    if (audienceMode === "manual") {
      return { criteria: { groups: [] }, manual_school_ids: manualSchoolIds };
    }
    return { criteria: { groups: isMeetingTask ? fieldGroups : groups }, manual_school_ids: null };
  }

  function buildSuccessCriteria() {
    if (isMeetingTask) {
      return {
        groups: meetingRequirementGroups.map(g => ({
          ...g, conditions: g.conditions.map(c => ({ ...c, ...stageScopePayload(c) })),
        })),
      };
    }
    if (successMode === "custom") return { groups: successGroups };
    return null; // "none"
  }
  const trackSuccess = isMeetingTask ? true : successMode !== "none";

  const looksLikeMissingMeetingTask = isMeetingTask || groups.some(g => g.conditions.some(c => c.type === "meeting" && c.negate));

  // Auto-suggest (never overwrite) the built-in template the first time the message step
  // opens with an empty subject/body.
  useEffect(() => {
    if (phase === "message" && looksLikeMissingMeetingTask && !subject && !bodyTemplate) {
      const tpl = isMeetingTask ? MEETING_TASK_BUILT_IN_TEMPLATE : BUILT_IN_TEMPLATE;
      setSubject(tpl.subject);
      setBodyTemplate(tpl.body_template);
      setBodyHtml("");
      setSelectedTemplateId(tpl.id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  function applyTemplate(templateId) {
    setSelectedTemplateId(templateId);
    if (!templateId) return;
    const tpl = templateId === MEETING_TASK_BUILT_IN_TEMPLATE.id
      ? MEETING_TASK_BUILT_IN_TEMPLATE
      : templateId === BUILT_IN_TEMPLATE.id
      ? BUILT_IN_TEMPLATE
      : templates.find(t => t.id === templateId);
    if (tpl) {
      setSubject(tpl.subject || "");
      setBodyTemplate(tpl.body_template || "");
      setBodyHtml(tpl.body_html || "");
    }
  }

  async function handleSaveTemplate() {
    if (!newTemplateName.trim()) return;
    setSavingTemplate(true);
    try {
      const res = await axios.post("/tasks/templates", {
        name: newTemplateName.trim(), subject, body_template: bodyTemplate, body_html: bodyHtml || null,
      });
      setTemplates(prev => [res.data, ...prev]);
      setSelectedTemplateId(res.data.id);
      setShowSaveTemplate(false);
      setNewTemplateName("");
    } catch {
      setError("שמירת התבנית נכשלה — נסה שוב.");
    } finally {
      setSavingTemplate(false);
    }
  }

  // Generalized (not tied to `groups`) so the same save/load flow works for both the
  // general-path audience builder and the meeting-path field filter (`fieldGroups`) — the
  // caller passes whichever setter is active for the phase currently rendering the picker.
  function applyAudience(audienceId, setTargetGroups) {
    setSelectedAudienceId(audienceId);
    if (!audienceId) return;
    const aud = audiences.find(a => a.id === audienceId);
    if (aud?.criteria?.groups?.length) {
      setTargetGroups(aud.criteria.groups);
    }
  }

  async function handleSaveAudience(currentGroups) {
    if (!newAudienceName.trim()) return;
    setSavingAudience(true);
    setAudienceSaveError(null);
    try {
      const res = await axios.post("/tasks/audiences", {
        name: newAudienceName.trim(), criteria: { groups: currentGroups },
      });
      setAudiences(prev => [res.data, ...prev]);
      setSelectedAudienceId(res.data.id);
      setShowSaveAudience(false);
      setNewAudienceName("");
    } catch {
      // Shown inline in the widget itself (not the wizard's shared `error`, which only
      // renders on the review step — a save attempted on an earlier step would otherwise
      // fail with zero visible feedback, looking exactly like a no-op.
      setAudienceSaveError("שמירת הקהל נכשלה — נסה שוב.");
    } finally {
      setSavingAudience(false);
    }
  }

  async function handleUpdateAudience(currentGroups) {
    if (!newAudienceName.trim() || !editingAudienceId) return;
    setSavingAudience(true);
    setAudienceSaveError(null);
    try {
      const res = await axios.patch(`/tasks/audiences/${editingAudienceId}`, {
        name: newAudienceName.trim(), criteria: { groups: currentGroups },
      });
      setAudiences(prev => prev.map(a => a.id === editingAudienceId ? res.data : a));
      setShowSaveAudience(false);
      setNewAudienceName("");
      setEditingAudienceId(null);
    } catch {
      setAudienceSaveError("עדכון הקהל נכשל — נסה שוב.");
    } finally {
      setSavingAudience(false);
    }
  }

  async function handleDeleteAudience(audienceId) {
    await axios.delete(`/tasks/audiences/${audienceId}`);
    setAudiences(prev => prev.filter(a => a.id !== audienceId));
    if (editingAudienceId === audienceId) {
      setEditingAudienceId(null);
      setShowSaveAudience(false);
      setNewAudienceName("");
    }
  }

  // Shared "קהל שמור" save/load/clear widget — three same-sized pill buttons. Loading opens
  // the shared SavedAudiencesModal (a proper dialog with search, since an inline list gets
  // cramped once there are many saved audiences); the modal itself doesn't know which phase
  // opened it, so we stash setTargetGroups/emptyGroups in audienceModalTarget when opening it.
  function renderAudiencePicker(currentGroups, setTargetGroups, emptyGroups) {
    const hasSelection = currentGroups.some(g => g.conditions.some(c => c.type === "meeting" || !!c.field));
    const pillBase = "text-xs px-3 py-1.5 rounded-full font-medium whitespace-nowrap disabled:opacity-40 inline-flex items-center gap-1";
    return (
      <div className="border border-slate-200 rounded-lg p-2.5 w-fit">
        <div className="flex items-center gap-2 flex-wrap">
          {showSaveAudience ? (
            <div className="flex items-center gap-1.5">
              <label htmlFor="new-audience-name" className="sr-only">שם הקהל</label>
              <input
                id="new-audience-name"
                autoFocus
                value={newAudienceName}
                onChange={e => setNewAudienceName(e.target.value)}
                onKeyDown={e => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    editingAudienceId ? handleUpdateAudience(currentGroups) : handleSaveAudience(currentGroups);
                  }
                }}
                placeholder="שם הקהל לשמירה"
                className="text-xs border border-slate-200 rounded-lg px-2 py-1.5"
              />
              <button
                onClick={() => editingAudienceId ? handleUpdateAudience(currentGroups) : handleSaveAudience(currentGroups)}
                disabled={savingAudience || !newAudienceName.trim()}
                className={`${pillBase} bg-blue-600 text-white hover:bg-blue-700 disabled:hover:bg-blue-600`}
              >
                {savingAudience ? "שומר..." : editingAudienceId ? "עדכן קהל" : "שמור"}
              </button>
              <button
                onClick={() => { setShowSaveAudience(false); setAudienceSaveError(null); setEditingAudienceId(null); }}
                className="text-xs text-slate-500 hover:underline whitespace-nowrap"
              >
                ביטול
              </button>
            </div>
          ) : (
            <button
              onClick={() => setShowSaveAudience(true)}
              disabled={!hasSelection}
              className={`${pillBase} bg-emerald-50 text-emerald-700 hover:bg-emerald-100 disabled:hover:bg-emerald-50`}
            >
              <span aria-hidden="true">💾</span> שמור סינון
            </button>
          )}
          <button
            type="button"
            onClick={() => { setAudienceModalTarget({ setTargetGroups, emptyGroups }); setShowSavedAudiencesModal(true); }}
            disabled={audiences.length === 0}
            className={`${pillBase} bg-blue-50 text-blue-700 hover:bg-blue-100 disabled:hover:bg-blue-50`}
          >
            <span aria-hidden="true">📂</span> {`טען סינון${audiences.length ? ` (${audiences.length})` : ""}...`}
          </button>
          <button
            type="button"
            onClick={() => { setTargetGroups(emptyGroups); setSelectedAudienceId(""); setEditingAudienceId(null); setShowSaveAudience(false); }}
            disabled={!hasSelection}
            className={`${pillBase} bg-slate-100 text-slate-500 hover:bg-slate-200 disabled:hover:bg-slate-100`}
          >
            נקה בחירה
          </button>
        </div>
        {showSaveAudience && audienceSaveError && (
          <p role="alert" className="text-xs text-red-600 mt-1.5">{audienceSaveError}</p>
        )}
      </div>
    );
  }

  // Live "how many schools match" preview — debounced, re-runs whenever the audience
  // definition changes on either path.
  useEffect(() => {
    const { criteria, manual_school_ids } = audiencePayload();
    const hasAudience = (manual_school_ids && manual_school_ids.length > 0) || criteria.groups.some(g => g.conditions.length > 0);
    if (!hasAudience) { setPreview(null); setPreviewLoading(false); setPreviewFailed(false); return; }
    setPreviewLoading(true);
    setPreviewFailed(false);
    // The division choices and their summary are decided against this list, so a response to an
    // earlier audience must never overwrite a newer one.
    let stale = false;
    const timer = setTimeout(() => {
      axios.post("/tasks/preview", { criteria, manual_school_ids, academic_year: academicYear })
        .then(r => { if (!stale) setPreview(r.data); })
        .catch(() => { if (!stale) { setPreview(null); setPreviewFailed(true); } })
        .finally(() => { if (!stale) setPreviewLoading(false); });
    }, 400);
    return () => { stale = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isMeetingTask, audienceMode, academicYear, previewAttempt, JSON.stringify(fieldGroups), JSON.stringify(manualSchoolIds), JSON.stringify(groups)]);

  async function handleAttachmentUpload(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      // Round 13 — uploaded immediately (not deferred to after task creation): task creation
      // sends the first wave of messages right away (round 2), so the real storage_key must
      // already exist by the time attemptCreate's POST /tasks/ fires, or that first wave goes
      // out with no attachment at all.
      const form = new FormData();
      form.append("file", file);
      const up = await axios.post("/tasks/attachments/upload", form);
      setAttachments(prev => [...prev, { storageKey: up.data.storage_key, filename: file.name }]);
    } catch (err) {
      // Diagnostic (round 13.1) — surfaces the real status/detail instead of a generic string,
      // since every direct backend test of this endpoint succeeded and the failure could only
      // be reproduced live in the browser.
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail || err?.message;
      setError(`העלאת הקובץ נכשלה${status ? ` (קוד ${status})` : ""}${detail ? `: ${detail}` : " — נסה שוב."}`);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  const { save: roundSave, modal: roundConflictsModal } = useRoundSave();
  const roundExclusionsSaved = useRef(null); // the list already saved on the round
  const retryAfterConflicts = useRef(false);

  async function attemptCreate({ confirmOutlook = false, overrideChannel, excludedIds, overrides } = {}) {
    const effectiveChannel = overrideChannel || channel;
    setSubmitting(true);
    setError(null);
    try {
      const { criteria, manual_school_ids } = audiencePayload();
      // Before the task: its list may leave an advisor the round still lists, which the server refuses.
      // When the round's other tasks disagree with the new list, the "בעיות" window decides first.
      if (roundExclusionsDiffer && syncRoundExclusions && roundExclusionsSaved.current !== exclusionsKey(advisorExclusions)) {
        let saved = false;
        let failed = false;
        retryAfterConflicts.current = false;
        await roundSave(
          resolutions => axios.patch(`/rounds/${roundContext.round.id}`, { advisor_exclusions: advisorExclusions || {}, conflict_resolutions: resolutions }),
          () => {
            saved = true;
            roundExclusionsSaved.current = exclusionsKey(advisorExclusions);
            if (retryAfterConflicts.current) { retryAfterConflicts.current = false; attemptCreate({ confirmOutlook, overrideChannel, excludedIds, overrides }); }
          },
          () => { failed = true; setError("עדכון רשימת \"יועצים שקובעים לעצמם\" של הסבב נכשל — המשימה לא נוצרה, נסו שוב."); },
        );
        if (!saved) { retryAfterConflicts.current = !failed; return; }
      }
      const res = await axios.post("/tasks/", {
        client_request_id: clientRequestId.current,
        name,
        criteria,
        manual_school_ids,
        academic_year: academicYear,
        success_criteria: buildSuccessCriteria(),
        track_success: trackSuccess,
        is_meeting_task: isMeetingTask,
        excluded_school_ids: [...new Set([...(excludedIds || excludedSchoolIds || []), ...roundSkipIds, ...removedIds])],
        removed_school_ids: [...new Set([...(excludedIds || excludedSchoolIds || []), ...removedIds])],
        meeting_overrides: withRequestCaps(overrides || meetingOverrides),
        round_id: roundContext?.round.id || null,
        include_open_requests: !!(roundContext && includeOpenRequests),
        advisor_exclusions: isMeetingTask ? (advisorExclusions || {}) : null,
        message_config: {
          recipient_role: recipientRole,
          channel: effectiveChannel,
          subject,
          body_template: bodyTemplate,
          body_html: bodyHtml || null,
          attachment_keys: attachments.map(a => ({ key: a.storageKey, filename: a.filename })),
        },
        scheduled_for: scheduledFor ? new Date(scheduledFor).toISOString() : null,
        confirm_outlook_limit: confirmOutlook,
      });
      const task = res.data;

      setOutlookLimitWarning(null);
      onCreated(task.id);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 409 && detail?.outlook_limit_exceeded) {
        setOutlookLimitWarning(detail);
      } else if (isTaskNameTaken(err)) {
        setServerTakenNames(prev => [...prev, name.trim()]);
        setOutlookLimitWarning(null);
        setNameTakenAttempted(true);
        setShowNameTakenModal(true);
        setStep(1);
      } else if (!err?.response) {
        setError("לא התקבלה תשובה מהשרת — ייתכן שהמשימה כבר נוצרה. לחיצה נוספת על \"יצירת המשימה\" לא תיצור משימה כפולה.");
      } else {
        setError(detail?.code === "outside_round" ? detail.message : "יצירת המשימה נכשלה — נסה שוב.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function switchChannelAndCreate() {
    setSwitchingChannel(true);
    setChannel("email_resend");
    try {
      await attemptCreate({ overrideChannel: "email_resend" });
    } finally {
      setSwitchingChannel(false);
    }
  }

  // Flattened `meetingRequirementGroups` conditions, shaped for POST /tasks/meetings/check —
  // only meaningful once a meeting type + at least one participant role is chosen (an empty/
  // half-filled requirement has nothing to check yet).
  function meetingRequirementsPayload() {
    return meetingRequirementGroups.flatMap(g => g.conditions).map(c => {
      const segments = c.date_segments || [];
      const froms = segments.map(s => s.date_from).filter(Boolean).sort();
      const tos = segments.map(s => s.date_to).filter(Boolean).sort();
      return {
        meeting_service_type: c.meeting_service_type,
        // Aggregated min/max span — the backend only uses date_from/date_to here for the
        // advisor_access-window display (see _check_meeting_problems), not for actual
        // availability computation (that happens later from the stored condition's own
        // date_segments, at send time — see tasks_router._build_meeting_ranges).
        date_from: froms[0] || "", date_to: tos[tos.length - 1] || "",
        advisor_mode: c.advisor_mode || "default", advisor_ids: c.advisor_ids || [],
        duration_mode: c.duration_mode || "default", duration_minutes: c.duration_minutes,
        participant_roles: c.participant_roles || [],
        participant_source: participantSource(c) || "roles",
        ...stageScopePayload(c),
        gefen_current_split: c.meeting_service_type === BY_SERVICE ? c.gefen_current_split || null : null,
        use_field_days: !!c.use_field_days,
      };
    });
  }

  // Runs after the (general-task-only, round 6) contact-resolution step clears — meeting tasks
  // no longer go through this at all, see handleCreateClick below.
  async function proceedAfterContacts() {
    await attemptCreate();
  }

  // Round 6: unified pre-creation check for 'קביעת פגישות' tasks — replaces both the old call
  // to /tasks/contacts/check AND the separate /tasks/meetings/check call for meeting tasks
  // specifically. Opens the unified TaskMeetingResolutionModal (coordinator + participants +
  // meeting defaults, blocking) whenever any school has a problem.
  async function proceedMeetingCheck() {
    const requirements = meetingRequirementsPayload().filter(r => r.meeting_service_type && r.participant_roles.length);
    if (!requirements.length) {
      await attemptCreate();
      return;
    }
    setCheckingMeetings(true);
    try {
      const { criteria, manual_school_ids } = checkAudiencePayload();
      const res = await axios.post("/tasks/meetings/check", {
        criteria, manual_school_ids, meeting_requirements: requirements, channel, academic_year: academicYear,
        round_id: roundContext?.round.id || null, advisor_exclusions: advisorExclusions || {},
      });
      const hasIssues = (res.data?.schools?.length || 0) > 0;
      setCheckingMeetings(false);
      if (hasIssues) {
        setShowMeetingResolutionModal(true);  // it lists the self-scheduled schools too
        return;
      }
      // Informational windows, one after the other, before creating.
      const selfScheduled = res.data?.self_scheduled?.length ? res.data.self_scheduled : null;
      const fallback = res.data?.participants_fallback?.length ? res.data : null;
      if (selfScheduled || fallback) {
        setSelfScheduledNotice(selfScheduled);
        setParticipantsFallbackNotice(fallback);
        return;
      }
    } catch {
      setCheckingMeetings(false);
      // non-blocking on a failed check itself — fall through to creation
    }
    await attemptCreate();
  }

  // Runs before the actual POST /tasks/. Meeting-scheduling tasks skip /tasks/contacts/check
  // entirely (round 6 — that coordinator-contact check is now folded into the unified
  // /tasks/meetings/check + TaskMeetingResolutionModal instead). General tasks are unchanged:
  // checks whether the audience has schools with no resolvable contact for the chosen role/
  // channel, and if so opens the interactive resolution modal instead of creating immediately
  // (round-2 redesign).
  // A general task's {booking_link} opens on the card's accompanying advisor — the check asks
  // "which of them" for schools with 2+ (tasks_router._plain_link_advisors).
  const needsPlainBookingLink = !isMeetingTask && bodyTemplate.includes("{booking_link}");

  async function handleCreateClick() {
    setError(null);
    if (isMeetingTask) {
      await proceedMeetingCheck();
      return;
    }
    setCheckingContacts(true);
    try {
      const { criteria, manual_school_ids } = checkAudiencePayload();
      const res = await axios.post("/tasks/contacts/check", {
        criteria, manual_school_ids, recipient_role: recipientRole, channel, is_meeting_task: isMeetingTask, academic_year: academicYear,
        needs_booking_link: needsPlainBookingLink, meeting_overrides: meetingOverrides,
      });
      if ((res.data?.missing_count || 0) > 0 || (res.data?.advisor_problem_count || 0) > 0) {
        setShowContactModal(true);
      } else {
        await proceedAfterContacts();
      }
    } catch {
      await proceedAfterContacts();
    } finally {
      setCheckingContacts(false);
    }
  }

  // advisorExclusions is undefined only until the org's default list arrives (or fails → {}).
  // "צור משימה לסבב": exactly what each school will be asked (POST /tasks/round-requests-preview —
  // the send path itself, as a dry run). Re-read only when something that decides the requests
  // changes (not the booking questions, not "הסר מהמשימה").
  const [requestsPreview, setRequestsPreview] = useState(null); // {key, bySchool} | {key, failed: true}
  const previewIdsKey = wholeRound && roundSplit
    ? [...roundSplit.send, ...roundSplit.open, ...roundSplit.mismatch].map(x => x.school_id).sort().join(",") : "";
  const requestsCondKey = JSON.stringify(meetingRequirementGroups.map(g => g.conditions.map(c => ({
    ...c, allow_time_range_search: null, min_free_window_minutes: null, start_grid_minutes: null,
  }))));
  // A meeting with no participants is never built (_build_meeting_ranges): until the question is
  // answered, the dry run assumes every role — the meetings asked are the same, only who attends.
  function previewCriteria() {
    const tree = buildSuccessCriteria();
    return {
      ...tree,
      groups: tree.groups.map(g => ({
        ...g,
        conditions: g.conditions.map(c => (c.participant_roles?.length ? c : {
          ...c, participant_roles: ["principal", "secretary", "finance_contact", "meeting_coordinator"],
        })),
      })),
    };
  }
  // "רשימת פגישות" edits: fewer meetings = this task only ({sid: {"MM|type": n}} →
  // meeting_overrides[sid].request_caps, tasks_router._apply_request_caps); more = the round itself
  // (raiseRoundMeetings, after the table's confirmation), then the list is read again.
  const [requestCaps, setRequestCaps] = useState({});
  const [roundPlan, setRoundPlan] = useState(() => roundContext?.round.school_plan || {});
  const [roundVersion, setRoundVersion] = useState(0);
  function setRequestCap(sid, key, n) {
    setRequestCaps(prev => {
      const school = key === null ? {} : { ...(prev[sid] || {}) };
      if (key !== null) {
        if (n === null) delete school[key]; else school[key] = n;
      }
      const next = { ...prev };
      if (Object.keys(school).length) next[sid] = school; else delete next[sid];
      return next;
    });
  }
  function withRequestCaps(base) {
    if (!wholeRound) return base;
    const ids = Object.keys(requestCaps).filter(sid => roundSendIds.includes(sid));
    if (!ids.length) return base;
    const out = { ...(base || {}) };
    for (const sid of ids) out[sid] = { ...(out[sid] || {}), request_caps: requestCaps[sid] };
    return out;
  }
  // One school's month of a part (or both parts of a combined גפן+שוטף meeting) raised by the
  // difference, through the round's own save (its conflict check included). Resolves true when saved.
  function raiseRoundMeetings({ schoolId, month, parts, from, to }) {
    const entry = roundPlan[schoolId] || {};
    const body = {};
    for (const part of parts) {
      const months = { ...(entry[part]?.months || {}) };
      months[month] = (Number(months[month]) || 0) + (to - from);
      body[part] = { months };
    }
    return new Promise(resolve => {
      roundSave(
        resolutions => axios.patch(`/rounds/${roundContext.round.id}`, { school_plan: { [schoolId]: body }, conflict_resolutions: resolutions }),
        res => {
          if (res?.data?.school_plan) setRoundPlan(res.data.school_plan);
          setRoundVersion(v => v + 1);
          loadRoundState();
          resolve(true);
        },
        () => resolve(false),
        () => resolve("cancelled"), // the manager went back from the conflicts window — nothing failed
      );
    });
  }
  const requestsKey = `${previewIdsKey}|${advisorExclusions === undefined ? "" : exclusionsKey(advisorExclusions)}|${requestsCondKey}|${JSON.stringify(meetingOverrides)}|${roundVersion}`;
  useEffect(() => {
    if (!wholeRound || phase !== "meeting_audience" || !previewIdsKey || advisorExclusions === undefined) return;
    if (requestsPreview?.key === requestsKey) return;
    let alive = true;
    const t = setTimeout(() => {
      axios.post("/tasks/round-requests-preview", {
        round_id: roundContext.round.id, academic_year: academicYear, success_criteria: previewCriteria(),
        school_ids: previewIdsKey.split(","), advisor_exclusions: advisorExclusions || {}, meeting_overrides: meetingOverrides,
      })
        .then(r => { if (alive) setRequestsPreview({ key: requestsKey, bySchool: Object.fromEntries((r.data.schools || []).map(x => [x.school_id, x])) }); })
        .catch(() => { if (alive) setRequestsPreview(prev => ({ key: requestsKey, failed: true, bySchool: prev?.bySchool })); });
    }, 300);
    return () => { alive = false; clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wholeRound, phase, requestsKey]);
  // The round decides everything but the booking questions; when it lacks an answer the card
  // needs (e.g. a division choice), "עריכה מלאה" is where it's given.
  // The participants decide whether a division is needed (needsStageScope), so the real ones are
  // kept; before any is picked, a role that needs one is assumed — never a gap missed.
  const wholeRoundGaps = wholeRound && meetingRequirementGroups.some(g => g.conditions.some(c =>
    !isMeetingRequirementComplete({
      ...c, participant_roles: c.participant_roles?.length ? c.participant_roles : ["principal"],
      participant_source: participantSource(c) || "roles",
      allow_time_range_search: false, min_free_window_minutes: 0, start_grid_minutes: 30,
    }, asksStageScope)));

  const canNextFromMeetingAudience = isMeetingTask && nameSet && advisorExclusions !== undefined && (
    audienceMode === "manual" ? manualSchoolIds.length > 0 : fieldGroups.some(g => g.conditions.length > 0)
  );
  const canNextFromAudience = !isMeetingTask && nameSet && (
    audienceMode === "manual" ? manualSchoolIds.length > 0 : groups.some(g => g.conditions.length > 0)
  );
  const canNextFromSuccess = !isMeetingTask && !!successMode && (successMode !== "custom" || successGroups.some(g => g.conditions.length > 0));
  const canNextFromMessage = recipientRole && channel && bodyTemplate.trim().length > 0;

  const canGoNext = {
    meeting_audience: canNextFromMeetingAudience,
    audience: canNextFromAudience,
    success: canNextFromSuccess,
    message: canNextFromMessage,
    review: true,
  }[phase];

  const messageBadges = buildMessageBadges({ isMeetingTask, looksLikeMissingMeetingTask, recipientRole });

  // Every "פגישה" card must be fully filled (type/dates/participants) before leaving this
  // step — checked on click (not folded into canGoNext/disabled) so an incomplete attempt can
  // surface a visible alert + red-bordered fields (ConditionGroupsEditor's
  // showValidationErrors) instead of the button just silently staying disabled.
  const meetingRequirementsComplete = meetingRequirementGroups.some(g => g.conditions.length > 0)
    && meetingRequirementGroups.every(g => g.conditions.every(c => isMeetingRequirementComplete(c, asksStageScope)));

  // The division question depends on a fresh school list: wait while it reloads, and block if it
  // failed to load. Otherwise the question would just disappear and six-year schools would
  // silently get one merged meeting.
  const meetingStepAwaitsPreview = phase === "meeting_audience" && isMeetingTask && previewLoading;
  const meetingStepPreviewFailed = phase === "meeting_audience" && isMeetingTask && !previewLoading && previewFailed;

  function handleNextClick() {
    if (step === 1 && nameTaken) {
      setNameTakenAttempted(true);
      setShowNameTakenModal(true);
      return;
    }
    if (phase === "meeting_audience" && isMeetingTask) {
      if (!meetingRequirementsComplete) {
        setMeetingReqAttempted(true);
        return;
      }
      if (roundProblems.length) return; // listed on the step
      if (stageScopeCards.some(c => countStageScopeOverrides(c.cond) > 0)) {
        setShowStageScopeSummary(true);
        return;
      }
    }
    setStep(s => s + 1);
  }

  const customizeCond = stageScopeCustomizeTarget
    && meetingRequirementGroups[stageScopeCustomizeTarget.gi]?.conditions[stageScopeCustomizeTarget.ci];

  // Bag of everything describeCondition/ConditionGroupsEditor need to resolve raw stored
  // values (field/goal/division/control-letter) to Hebrew labels — built once per render
  // instead of threading 5 separate props through every call site.
  const taskFieldMeta = { fieldOptions, goalOptions, divisionOptions, controlLetterFields };

  return (
    <div className="fixed inset-0 z-[65] flex items-center justify-center bg-black/40 backdrop-blur-sm" dir="rtl">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-wizard-title"
        onKeyDown={handleKeyDown}
        className={`bg-white shadow-2xl rounded-2xl w-full mx-4 max-h-[90vh] flex flex-col ${wholeRound && phase === "meeting_audience" ? "max-w-[min(96vw,1400px)]" : "max-w-2xl"}`}
      >
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="task-wizard-title" className="font-bold text-slate-800">
            {wholeRound && phase === "meeting_audience" ? "הפגישות שיישלחו" : PHASE_TITLES[phase]} — שלב {step} מתוך {PHASES.length}
          </h2>
          <button onClick={onClose} aria-label="סגור" className="p-1.5 rounded-lg hover:bg-slate-100 text-slate-400">
            <svg aria-hidden="true" className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-4">
          {phase === "meeting_audience" && (
            <div className="space-y-4">
              {!wholeRound && (
                <div>
                  <span className="block text-[1.2rem] font-semibold text-black mb-1">שנת לימודים</span>
                  <AcademicYearSelector value={academicYear} onChange={setAcademicYear} borderClassName="border-black" />
                </div>
              )}
              <div>
                <label htmlFor="task-name" className="block text-[1.2rem] font-semibold text-black mb-1">
                  שם המשימה <span role="alert" className="text-red-600 font-normal text-xs">(שדה חובה)</span>
                </label>
                <input
                  id="task-name"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  placeholder='למשל: "קביעת פגישות גפן — רבעון 1"'
                  aria-invalid={showNameTakenError}
                  aria-describedby={showNameTakenError ? "task-name-error" : undefined}
                  className={`w-full text-sm border rounded-lg px-3 py-2 outline-none ${showNameTakenError ? "border-red-500 focus:border-red-600" : "border-black focus:border-blue-400"}`}
                />
                {showNameTakenError && (
                  <p id="task-name-error" role="alert" className="text-xs text-red-600 mt-1">{taskNameTakenMessage(name)}</p>
                )}
              </div>

              {wholeRound && (
                <div role="note" className="text-sm bg-indigo-50 text-indigo-900 rounded-lg px-3 py-2 mt-4 flex flex-col gap-1">
                  <span>
                    המשימה נבנתה מהגדרות הסבב <b>{roundContext.round.name}</b>: בתי הספר, סוגי הפגישות, החודשים ופיזי/מרחוק.
                    {" "}כל בית ספר יקבל מייל אחד עם קישור אחד, ובו כפתור נפרד לכל פגישה — כל אחד בתקופה שלה.
                  </span>
                  <span>עברו על הרשימה למטה, וענו על השאלות שהסבב לא שואל.</span>
                  <button type="button" onClick={() => setFullEdit(true)} className="text-xs text-indigo-700 underline w-fit">
                    עריכה מלאה של המשימה (סינון, סוג פגישה ותאריכים)
                  </button>
                </div>
              )}
              {roundContext && !wholeRound && (
                <p role="note" className="text-sm bg-indigo-50 text-indigo-900 rounded-lg px-3 py-2 mt-4">
                  משימה בסבב <b>{roundContext.round.name}</b>: {roundContext.schoolIds.length ? `נבחרו ${roundContext.schoolIds.length} בתי ספר מהסבב. ` : ""}
                  אפשר לסנן כרגיל — המערכת תשלח רק לבתי ספר של הסבב שעוד צריכים בקשה, ותדלג על מי שכבר קבע או כבר קיבל בקשה במשימה אחרת של הסבב. סוג הפגישה והתאריכים מולאו לפי הסבב.
                </p>
              )}

              {!wholeRound && <>
              <div className="pt-8">
                <p className="text-[1.2rem] font-semibold text-black mb-2">אילו בתי ספר ייכללו במשימה? (נא לסנן)</p>
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 border border-black rounded-lg p-1 w-fit">
                    <button
                      type="button"
                      onClick={() => setAudienceMode("filter")}
                      className={`text-xs px-3 py-1.5 rounded-md font-medium ${audienceMode === "filter" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-50"}`}
                    >
                      סינון לפי שדות
                    </button>
                    <button
                      type="button"
                      onClick={() => setAudienceMode("manual")}
                      className={`text-xs px-3 py-1.5 rounded-md font-medium ${audienceMode === "manual" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-50"}`}
                    >
                      בחירה ידנית
                    </button>
                  </div>
                  {audienceMode === "filter" && renderAudiencePicker(fieldGroups, setFieldGroups, [newConditionGroup(["field"])])}
                </div>
              </div>

              {audienceMode === "filter" ? (
                <ConditionGroupsEditor
                  groups={fieldGroups} setGroups={setFieldGroups} fieldOptions={fieldOptions} meetingTypes={meetingTypes}
                  allSchools={allSchools} allowedTypes={["field"]}
                  goalOptions={goalOptions} divisionOptions={divisionOptions} budgetNameOptions={budgetNameOptions}
                  controlLetterFields={controlLetterFields} goalValueOptions={goalValueOptions}
                  goalValueContext="audience"
                  defaultGroupConditions={SCHOOL_DEFAULT_CONDITIONS}
                  nonRemovableFields={["client_status"]}
                />
              ) : (
                <div>
                  <button
                    type="button"
                    onClick={() => setShowSchoolPicker(true)}
                    className="text-sm px-4 py-2 rounded-xl font-medium bg-slate-100 text-slate-700 hover:bg-slate-200"
                  >
                    {manualSchoolIds.length > 0 ? `בחירת בתי ספר (${manualSchoolIds.length} נבחרו)` : "בחירת בתי ספר..."}
                  </button>
                  {showSchoolPicker && (
                    <SchoolMultiPickerModal
                      scopeAdmin
                      selectedIds={manualSchoolIds}
                      onChange={setManualSchoolIds}
                      onClose={() => setShowSchoolPicker(false)}
                    />
                  )}
                </div>
              )}

              {/* Moved right below the audience-defining UI (instead of below "פגישות") so the
                  match count is visible without scrolling every time a filter field changes.
                  Same immediate table + separate תזמון button as PersonTaskCreateWizard.jsx's
                  "יועץ מלווה" preview — list shown by default, with a collapse toggle to its
                  left (large orgs can have long match lists). */}
              {renderPreviewBox()}
              </>}

              {roundContext && preview && (
                <div className="text-sm border border-indigo-200 bg-indigo-50/60 rounded-lg px-3 py-2.5 flex flex-col gap-1.5">
                  {!roundSplit ? (
                    <span>{roundState?.failed ? "לא ניתן היה לבדוק מול הסבב — השרת ישמיט בכל מקרה בתי ספר שכבר קיבלו בקשה." : "בודק מול הסבב..."}</span>
                  ) : (
                    <>
                      {/* Only the first build says so here; a re-read (e.g. after choosing participants) keeps
                          the last list on screen with "מתעדכן…" next to its title, so the table never jumps. */}
                      {wholeRound && (!requestsPreview ? (
                        <span role="status" className="text-xs text-slate-500">בונה את רשימת הפגישות שיישלחו…</span>
                      ) : requestsPreview.key === requestsKey && requestsPreview.failed && (
                        <span role="alert" className="text-xs text-red-700">לא ניתן היה להציג את הפגישות לכל בית ספר — מוצג סיכום בלבד. המשימה עצמה תשלח לפי הגדרות הסבב.</span>
                      ))}
                      {wholeRound && roundCandidates.length > 0 ? (
                        <RoundRequestsTable
                          round={roundContext.round} rows={roundSendRows} removed={roundRemovedRows}
                          preview={requestsPreview?.bySchool || null}
                          refreshing={!!requestsPreview && requestsPreview.key !== requestsKey}
                          names={roundState?.names || {}} onRemove={removeSchool} onRestore={restoreSchool}
                          plan={roundPlan} caps={requestCaps} onCapChange={setRequestCap} onRaise={raiseRoundMeetings} />
                      ) : roundCandidates.length > 0 ? (
                        <AudienceEditList
                          title={`בתי ספר במשימה (${roundSendIds.length})`}
                          rows={roundSendRows.map(r => ({ school_id: r.school_id, label: schoolLabel(r), detail: roundRowDetail(r) }))}
                          removed={roundRemovedRows.map(r => ({ school_id: r.school_id, label: schoolLabel(r) }))}
                          onRemove={removeSchool} onRestore={restoreSchool}
                          onCustomize={id => setPartsSchoolId(id)} globalQuery={audienceQuery} idPrefix="round-audience"
                          removedNote={'הסרה מהמשימה לא משנה את הסבב: שם הם עדיין נחשבים "חסרה פגישה". בית ספר שלא צריך את הפגישה בסבב הזה — סמנו אצלו "התאמת פגישות".'}
                        />
                      ) : <span className="font-semibold text-slate-800">בתי ספר במשימה (0)</span>}
                      {partsNotice && <span role="status" className="text-xs text-emerald-700">{partsNotice}</span>}
                      {roundSplit.booked.length > 0 && <span className="text-slate-600">{roundSplit.booked.length} כבר קבעו את הפגישה בסבב — לא יקבלו בקשה.</span>}
                      {roundSplit.self.length > 0 && <span className="text-slate-600">{roundSplit.self.length} — היועץ קובע בעצמו את כל הפגישות שלהם — לא יקבלו בקשה.</span>}
                      {roundSplit.notNeeded.length > 0 && <span className="text-slate-600">{roundSplit.notNeeded.length} לא צריכים פגישה בסבב הזה (לפי התוכנית שלהם או "התאמת פגישות" בסבב) — לא יקבלו בקשה.</span>}
                      {roundSplit.advisorPending.length > 0 && <span className="text-orange-700">{roundSplit.advisorPending.length} — היועץ המלווה שלהם טרם הוגדר — לא יקבלו בקשה עד שיוגדר להם יועץ בכרטיס בית הספר.</span>}
                      {roundSplit.noPlan.length > 0 && <span className="text-red-700">{roundSplit.noPlan.length} בלי מספר פגישות בסבב (אין תוכנית בכרטיס) — לא יקבלו בקשה עד שיוגדר להם מספר בסבב.</span>}
                      {!wholeRound && roundContext.round.plan_mode === "plan" && roundSplit.send.length > 0 && (
                        <span className="text-slate-600">כל בית ספר יקבל קישור אחד עם בקשה נפרדת לכל פגישה שחסרה לו בסבב, כל אחת בחודש שלה לפי התוכנית.</span>
                      )}
                      {roundSplit.outside.length > 0 && <span className="text-slate-600">{roundSplit.outside.length} לא שייכים לסבב (או הוחרגו ממנו) — לא ייכללו.</span>}
                      {roundSplit.open.length > 0 && (
                        <span className="flex flex-col gap-1">
                          <span className="text-slate-600">
                            {roundSplit.open.length} כבר קיבלו בקשה פתוחה במשימה אחרת של הסבב
                            {` (${[...new Set(roundSplit.open.map(x => roundState.taskNames[x.request?.task_id]).filter(Boolean))].join(", ")})`}
                            {includeOpenRequests ? " — יקבלו בקשה נוספת." : " — לא יקבלו שוב."}
                          </span>
                          <label className="flex items-center gap-1.5 text-xs cursor-pointer w-fit">
                            <input type="checkbox" checked={includeOpenRequests} onChange={e => setIncludeOpenRequests(e.target.checked)} className="accent-blue-600" />
                            שלח גם להם (למשל אם התעלמו מהבקשה הקודמת)
                          </label>
                        </span>
                      )}
                      {roundSplit.mismatch.length > 0 && (
                        <span className="flex flex-col gap-1">
                          <span className="text-slate-600">
                            {roundSplit.mismatch.length} צריכים כעת פגישה {taskIsPhysical ? "מרחוק" : "פיזית"}, והמשימה הזו {taskIsPhysical ? "פיזית" : "מרחוק"}
                            {skipLocationMismatch ? " — לא ייכללו (צרו להם משימה נפרדת מהסבב)." : " — ייכללו בכל זאת."}
                          </span>
                          <label className="flex items-center gap-1.5 text-xs cursor-pointer w-fit">
                            <input type="checkbox" checked={!skipLocationMismatch} onChange={e => setSkipLocationMismatch(!e.target.checked)} className="accent-blue-600" />
                            כלול גם אותם במשימה הזו
                          </label>
                        </span>
                      )}
                      {roundSendIds.length === 0 && <span role="alert" className="text-red-600">אין בסינון הזה בית ספר שצריך בקשה.</span>}
                    </>
                  )}
                </div>
              )}

              {!wholeRound && <AdvisorExclusionsEditor value={advisorExclusions} onChange={setAdvisorExclusions} users={orgUsers} idPrefix="task-exclusions" />}
              {roundExclusionsDiffer && (
                <div className="bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 text-xs text-slate-700 flex flex-col gap-1">
                  <span>הרשימה במשימה הזו שונה מהרשימה של הסבב. בלי עדכון, הסבב ימשיך לספור את הפגישות של היועצים שהוצאו כפגישות חסרות.</span>
                  <label htmlFor="task-sync-round-exclusions" className="flex items-center gap-1.5 cursor-pointer w-fit">
                    <input id="task-sync-round-exclusions" type="checkbox" checked={syncRoundExclusions}
                      onChange={e => setSyncRoundExclusions(e.target.checked)} className="accent-blue-600" />
                    עדכן גם ברשימת הסבב
                  </label>
                </div>
              )}

              <div className="pt-1">
                <button type="button" onClick={() => setShowScheduleModal(true)}
                  className="text-xs px-3 py-1.5 rounded-lg font-medium bg-slate-100 text-slate-700 hover:bg-slate-200">
                  {scheduledFor ? `תזמון: ${new Date(scheduledFor).toLocaleString("he-IL")}` : <>תזמון סינון <span aria-hidden="true">🕐</span></>}
                </button>
              </div>

              {wholeRound && (
                <div className="border-t border-slate-100 pt-4 flex flex-col gap-3">
                  <span className="text-[1.2rem] font-semibold text-black block">שאלות נוספות</span>
                  {meetingReqAttempted && !meetingRequirementsComplete && !wholeRoundGaps && (
                    <p role="alert" className="text-xs text-red-700">יש לענות על כל השאלות המסומנות.</p>
                  )}
                  {/* One answer for every meeting card of the task. */}
                  <div className="flex flex-col gap-7">
                    <MeetingBookingQuestions
                      cond={meetingRequirementGroups[0]?.conditions[0] || {}} idPrefix="round-task" showErrors={meetingReqAttempted}
                      labelClassName="text-lg font-medium text-black" labels={ROUND_TASK_QUESTION_LABELS}
                      onChange={patch => setMeetingRequirementGroups(prev => prev.map(g => ({ ...g, conditions: g.conditions.map(c => ({ ...c, ...patch })) })))} />
                  </div>
                  {wholeRoundGaps && (
                    <p role="alert" className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                      בהגדרות הסבב חסרה תשובה שהמשימה צריכה (למשל בחירת חטיבה לבתי ספר שש־שנתיים).{" "}
                      <button type="button" onClick={() => setFullEdit(true)} className="underline font-semibold">לעריכה מלאה של המשימה</button>
                    </p>
                  )}
                  {roundProblems.length > 0 && (
                    <div role="alert" className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                      המשימה חורגת מהגדרות הסבב, ולכן אי אפשר להמשיך:
                      <ul className="list-disc pr-5">{roundProblems.map(p => <li key={p}>{p}</li>)}</ul>
                    </div>
                  )}
                </div>
              )}

              {!wholeRound && <div className="border-t border-slate-100 pt-4">
                <span className="text-[1.2rem] font-semibold text-black block mb-2">
                  אילו פגישות יש לקבוע?
                </span>
                <ConditionGroupsEditor
                  groups={meetingRequirementGroups}
                  setGroups={setMeetingRequirementGroups}
                  fieldOptions={fieldOptions}
                  meetingTypes={meetingTypes}
                  orgUsers={orgUsers}
                  allowedTypes={["meeting"]}
                  hideGroupChrome
                  forceMeetingNegateFalse
                  schoolsIncludeSixYear={asksStageScope}
                  onCustomizeStageScope={sixYearSchools.length > 0 ? (gi, ci) => setStageScopeCustomizeTarget({ gi, ci }) : undefined}
                  countStageScopeOverrides={countStageScopeOverrides}
                  addConditionLabel="הוסף פגישה"
                  showValidationErrors={meetingReqAttempted}
                  dateBounds={roundContext ? { min: roundContext.round.start_date, max: roundContext.round.end_date } : null}
                />
                {roundProblems.length > 0 && (
                  <div role="alert" className="mt-2 text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                    המשימה חורגת מהגדרות הסבב, ולכן אי אפשר להמשיך:
                    <ul className="list-disc pr-5">{roundProblems.map(p => <li key={p}>{p}</li>)}</ul>
                  </div>
                )}
              </div>}
            </div>
          )}

          {phase === "audience" && (
            <div className="space-y-4">
              <div>
                <span className="block text-[1.2rem] font-semibold text-black mb-1">שנת לימודים</span>
                <AcademicYearSelector value={academicYear} onChange={setAcademicYear} borderClassName="border-black" />
              </div>
              <div>
                <label htmlFor="task-name" className="block text-[1.2rem] font-semibold text-black mb-1">
                  שם המשימה <span role="alert" className="text-red-600 font-normal text-xs">(שדה חובה)</span>
                </label>
                <input
                  id="task-name"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  placeholder='למשל: "עדכון לקראת סוף שנה"'
                  className="w-full text-sm border border-black rounded-lg px-3 py-2 outline-none focus:border-blue-400"
                />
              </div>

              <div className="pt-8">
                <p className="text-[1.2rem] font-semibold text-black mb-2">אילו בתי ספר ייכללו במשימה? (נא לסנן)</p>
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 border border-black rounded-lg p-1 w-fit">
                    <button
                      type="button"
                      onClick={() => setAudienceMode("filter")}
                      className={`text-xs px-3 py-1.5 rounded-md font-medium ${audienceMode === "filter" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-50"}`}
                    >
                      סינון לפי שדות
                    </button>
                    <button
                      type="button"
                      onClick={() => setAudienceMode("manual")}
                      className={`text-xs px-3 py-1.5 rounded-md font-medium ${audienceMode === "manual" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-50"}`}
                    >
                      בחירה ידנית
                    </button>
                  </div>
                  {audienceMode === "filter" && renderAudiencePicker(groups, setGroups, [newConditionGroup()])}
                </div>
              </div>

              {audienceMode === "filter" ? (
                <ConditionGroupsEditor
                  groups={groups} setGroups={setGroups} fieldOptions={fieldOptions} meetingTypes={meetingTypes} allSchools={allSchools}
                  goalOptions={goalOptions} divisionOptions={divisionOptions} budgetNameOptions={budgetNameOptions}
                  controlLetterFields={controlLetterFields} goalValueOptions={goalValueOptions}
                  goalValueContext="audience"
                  defaultGroupConditions={SCHOOL_DEFAULT_CONDITIONS}
                  nonRemovableFields={["client_status"]}
                />
              ) : (
                <div>
                  <button
                    type="button"
                    onClick={() => setShowSchoolPicker(true)}
                    className="text-sm px-4 py-2 rounded-xl font-medium bg-slate-100 text-slate-700 hover:bg-slate-200"
                  >
                    {manualSchoolIds.length > 0 ? `בחירת בתי ספר (${manualSchoolIds.length} נבחרו)` : "בחירת בתי ספר..."}
                  </button>
                  {showSchoolPicker && (
                    <SchoolMultiPickerModal
                      scopeAdmin
                      selectedIds={manualSchoolIds}
                      onChange={setManualSchoolIds}
                      onClose={() => setShowSchoolPicker(false)}
                    />
                  )}
                </div>
              )}

              {renderPreviewBox()}

              <div className="pt-1">
                <button type="button" onClick={() => setShowScheduleModal(true)}
                  className="text-xs px-3 py-1.5 rounded-lg font-medium bg-slate-100 text-slate-700 hover:bg-slate-200">
                  {scheduledFor ? `תזמון: ${new Date(scheduledFor).toLocaleString("he-IL")}` : <>תזמון סינון <span aria-hidden="true">🕐</span></>}
                </button>
              </div>
            </div>
          )}

          {phase === "success" && (
            <div className="space-y-3">
              <p className="text-sm text-slate-600">
                כאן ניתן להגדיר תנאים המחשיבים את המשימה ככזו שהושלמה. למשל, להגדיר שכאשר שדה מסוים הופך מ-X ל-Y המשימה הושלמה עבור בית ספר מסוים.
              </p>

              <label className="flex items-start gap-2 border border-slate-200 rounded-xl p-3 cursor-pointer has-[:checked]:border-blue-400 has-[:checked]:bg-blue-50/50">
                <input type="radio" name="success-mode" checked={successMode === "custom"} onChange={() => setSuccessMode("custom")} className="mt-1" />
                <div className="flex-1">
                  <div className="text-sm font-medium text-slate-800">הגדרה מותאמת אישית</div>
                  {successMode === "custom" && (
                    <div className="mt-2 space-y-2">
                      <ConditionGroupsEditor
                        groups={successGroups} setGroups={setSuccessGroups} fieldOptions={fieldOptions} meetingTypes={meetingTypes} allSchools={allSchools}
                        goalOptions={goalOptions} divisionOptions={divisionOptions} budgetNameOptions={budgetNameOptions}
                        controlLetterFields={controlLetterFields} goalValueOptions={goalValueOptions} valueFieldLabel="מדד הצלחה"
                      />
                      {successGroups.some(g => g.conditions.length > 0) && (
                        <p className="text-xs text-slate-600 bg-slate-50 rounded-lg px-3 py-2">
                          המשימה תיחשב כהושלמה עבור בית ספר מסוים כאשר{" "}
                          {successGroups
                            .filter(g => g.conditions.length > 0)
                            .map(g => g.conditions.map(c => describeCondition(c, taskFieldMeta)).join(" וגם "))
                            .join(" או ")}.
                        </p>
                      )}
                    </div>
                  )}
                </div>
              </label>

              <label className="flex items-start gap-2 border border-slate-200 rounded-xl p-3 cursor-pointer has-[:checked]:border-blue-400 has-[:checked]:bg-blue-50/50">
                <input type="radio" name="success-mode" checked={successMode === "none"} onChange={() => setSuccessMode("none")} className="mt-1" />
                <div>
                  <div className="text-sm font-medium text-slate-800">שליחת הודעה בלבד (ללא מדד הצלחה)</div>
                  <div className="text-xs text-slate-500 mt-1">מתאים למשל להודעת מידע כללית — המשימה תעקוב רק אחרי מי קיבל הודעה, בלי אחוז הצלחה.</div>
                </div>
              </label>
            </div>
          )}

          {phase === "message" && (
            <div className="space-y-4">
              <label className="block">
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">נמען</span>
                <select value={recipientRole} onChange={e => setRecipientRole(e.target.value)}
                  className="w-full text-sm border border-black rounded-lg px-3 py-2 bg-white">
                  {RECIPIENT_ROLE_OPTIONS.map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
              </label>

              <label className="block">
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">ערוץ שליחה</span>
                <select value={channel} onChange={e => setChannel(e.target.value)}
                  className="w-full text-sm border border-black rounded-lg px-3 py-2 bg-white">
                  {CHANNEL_OPTIONS.map(c => {
                    const disabled = (c.value === "email_outlook" && !channelAvailability.email_outlook)
                      || (c.value === "whatsapp_twilio" && !channelAvailability.whatsapp_twilio);
                    return <option key={c.value} value={c.value} disabled={disabled}>{c.label}{disabled ? " (לא מחובר)" : ""}</option>;
                  })}
                </select>
              </label>

              <label className="block">
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">תבנית הודעה</span>
                <select value={selectedTemplateId} onChange={e => applyTemplate(e.target.value)}
                  className="w-full text-sm border border-black rounded-lg px-3 py-2 bg-white">
                  <option value="">בחר תבנית (אופציונלי)...</option>
                  <option value={isMeetingTask ? MEETING_TASK_BUILT_IN_TEMPLATE.id : BUILT_IN_TEMPLATE.id}>
                    {isMeetingTask ? MEETING_TASK_BUILT_IN_TEMPLATE.name : BUILT_IN_TEMPLATE.name}
                  </option>
                  {templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </label>

              <label className="block">
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">נושא (למייל)</span>
                <input value={subject} onChange={e => setSubject(e.target.value)}
                  className="w-full text-sm border border-black rounded-lg px-3 py-2" />
              </label>

              <div>
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">
                  תוכן ההודעה — לחצו על תגית כדי להוסיף אותה בנקודת הסמן. תגיות מסומנות ב-🔒 (כמו קישור קביעת הפגישה ורשימת הפגישות) יתווספו אוטומטית ולא ניתן להסירן, כי הן חיוניות לשליחת הבקשה.
                </span>
                <EditorBoundary><Suspense fallback={<div role="status" aria-label="טוען עורך" className="h-[300px] rounded-[0.6rem] border-[1.5px] border-slate-200 bg-white/80" />}>
                  <TemplateBodyEditor
                    value={bodyTemplate}
                    html={bodyHtml}
                    onChange={({ text, html }) => { setBodyTemplate(text); setBodyHtml(html); }}
                    badges={messageBadges}
                    ariaLabel="תוכן ההודעה"
                  />
                </Suspense></EditorBoundary>
              </div>

              {showSaveTemplate ? (
                <div className="flex items-center gap-2">
                  <label htmlFor="new-template-name" className="sr-only">שם התבנית</label>
                  <input
                    id="new-template-name"
                    value={newTemplateName}
                    onChange={e => setNewTemplateName(e.target.value)}
                    placeholder="שם התבנית לשמירה"
                    className="flex-1 text-sm border border-black rounded-lg px-3 py-1.5"
                  />
                  <button onClick={handleSaveTemplate} disabled={savingTemplate || !newTemplateName.trim()}
                    className="text-xs px-3 py-1.5 rounded-lg font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60 whitespace-nowrap">
                    {savingTemplate ? "שומר..." : "שמור"}
                  </button>
                  <button onClick={() => setShowSaveTemplate(false)} className="text-xs text-slate-500 hover:underline whitespace-nowrap">
                    ביטול
                  </button>
                </div>
              ) : (
                <button
                  onClick={() => setShowSaveTemplate(true)}
                  disabled={!bodyTemplate.trim()}
                  className="text-xs text-blue-700 hover:bg-blue-50 rounded-lg px-2 py-1 disabled:opacity-40 disabled:hover:bg-transparent"
                >
                  + שמור כתבנית חדשה לשימוש עתידי
                </button>
              )}

              <div>
                <span className="text-sm font-medium text-slate-700 mb-1.5 block">קבצים מצורפים</span>
                <label
                  htmlFor="task-attachment-input"
                  className="inline-flex items-center gap-1.5 text-xs font-medium px-3 py-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-50 cursor-pointer w-fit"
                >
                  <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
                  </svg>
                  {uploading ? "מעלה..." : "צירוף קובץ"}
                </label>
                <input id="task-attachment-input" type="file" onChange={handleAttachmentUpload} disabled={uploading}
                  aria-label="הוספת קובץ מצורף" className="sr-only" />
                <ul className="mt-1.5 space-y-1">
                  {attachments.map((a, i) => (
                    <li key={i} className="text-xs text-slate-500 flex items-center gap-2">
                      {a.filename}
                      <button onClick={() => setAttachments(prev => prev.filter((_, j) => j !== i))} className="text-red-500 hover:underline">הסר</button>
                    </li>
                  ))}
                </ul>
                {/* Round 13.1 — shown right here (not only on the later "review" step) so an
                    upload failure is visible immediately, at the moment it happens. */}
                {error && <p role="alert" className="mt-1.5 text-xs text-red-600 bg-red-50 rounded-lg px-2.5 py-1.5">{error}</p>}
              </div>
            </div>
          )}

          {phase === "review" && (
            <div className="space-y-3 text-sm">
              <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-2.5 items-start">
                <span className="font-semibold text-slate-700">שם המשימה:</span>
                <span>{name}</span>

                <span className="font-semibold text-slate-700">תזמון:</span>
                <span>
                  {scheduledFor
                    ? <>המשימה תופעל וההודעות יישלחו אוטומטית ב-<bdi>{new Date(scheduledFor).toLocaleString("he-IL")}</bdi></>
                    : "המשימה תיווצר וההודעות יישלחו מיד עם היצירה"}
                </span>

                <span className="font-semibold text-slate-700">קהל היעד:</span>
                <div>
                  {isMeetingTask && audienceMode === "manual" ? (
                    <span className="text-slate-600">{manualSchoolIds.length} בתי ספר נבחרו ידנית</span>
                  ) : (
                    <ul className="list-disc pr-5 space-y-0.5 text-slate-600">
                      {(isMeetingTask ? fieldGroups : groups).map((g, gi) => (
                        <li key={gi}>
                          {gi > 0 && <span className="font-bold text-blue-600">או: </span>}
                          {g.conditions.map(c => describeCondition(c, taskFieldMeta)).join(" וגם ")}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <span className="font-semibold text-slate-700">מדד הצלחה:</span>
                <span>
                  {isMeetingTask ? (
                    meetingRequirementGroups.flatMap(g => g.conditions).map(c => describeCondition(c, taskFieldMeta)).join(" וגם ")
                  ) : successMode === "none" ? (
                    "שליחת הודעה בלבד (ללא מדד הצלחה)"
                  ) : successMode === "custom" ? (
                    successGroups.map(g => g.conditions.map(c => describeCondition(c, taskFieldMeta)).join(" וגם ")).join(" או ")
                  ) : "—"}
                </span>

                {isMeetingTask && stageScopeCards.length > 0 && (
                  <>
                    <span className="font-semibold text-slate-700">בתי ספר שש-שנתיים:</span>
                    <ul className="space-y-0.5">
                      {stageScopeCards.map(card => {
                        const customCount = countStageScopeOverrides(card.cond);
                        return (
                          <li key={card.label}>
                            {card.label}: {stageScopeLabel(card.cond.stage_scope)}
                            {customCount > 0 && <> · {customCount} בתי ספר בהתאמה אישית</>}
                          </li>
                        );
                      })}
                    </ul>
                  </>
                )}

                {isMeetingTask && byServiceCards.length > 0 && (
                  <>
                    <span className="font-semibold text-slate-700">גפן+שוטף עם יועצים שונים:</span>
                    <ul className="space-y-0.5">
                      {byServiceCards.map(card => (
                        <li key={card.label}>
                          {card.label}: {GEFEN_CURRENT_SPLIT_OPTIONS.find(o => o.value === card.cond.gefen_current_split)?.label || "—"}
                        </li>
                      ))}
                    </ul>
                  </>
                )}

                <span className="font-semibold text-slate-700">נמען:</span>
                <span>{RECIPIENT_ROLE_OPTIONS.find(r => r.value === recipientRole)?.label}</span>

                <span className="font-semibold text-slate-700">ערוץ:</span>
                <span>{CHANNEL_OPTIONS.find(c => c.value === channel)?.label}</span>

                <span className="font-semibold text-slate-700">
                  בתי ספר התואמים {scheduledFor ? "את המצב הנוכחי (להערכה בלבד — ייבדק מחדש במועד התזמון)" : "כרגע"}:
                </span>
                <span><b>{preview?.count ?? "—"}</b></span>
              </div>
              {error && <p role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}
            </div>
          )}
        </div>

        {meetingStepPreviewFailed && (
          <div role="alert" className="flex items-center justify-between gap-3 text-xs text-red-600 bg-red-50 px-6 py-2">
            <span>לא ניתן היה לטעון את רשימת בתי הספר, ולכן אי אפשר לדעת אילו בתי ספר שש-שנתיים נכללים במשימה.</span>
            <button type="button" onClick={() => setPreviewAttempt(n => n + 1)} className="font-semibold underline whitespace-nowrap">נסה שוב</button>
          </div>
        )}
        <div className="flex justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <button
            onClick={() => setStep(s => Math.max(1, s - 1))}
            disabled={step === 1}
            className="px-4 py-2 rounded-xl text-sm font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-40"
          >
            הקודם
          </button>
          {phase !== "review" ? (
            <button
              onClick={handleNextClick}
              disabled={!canGoNext || meetingStepAwaitsPreview || meetingStepPreviewFailed}
              className="px-4 py-2 rounded-xl text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60"
            >
              {meetingStepAwaitsPreview ? "מעדכן רשימה..." : "הבא"}
            </button>
          ) : (
            <button
              onClick={handleCreateClick}
              disabled={submitting || checkingContacts || checkingMeetings}
              className="px-4 py-2 rounded-xl text-sm font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60"
            >
              {checkingContacts ? "בודק פרטי קשר..." : checkingMeetings ? "בודק פרטי תיאום..." : submitting ? "יוצר משימה..." : "יצירת המשימה"}
            </button>
          )}
        </div>
      </div>

      {customizeCond && (
        <StageScopeCustomizeModal
          meetingLabel={meetingCardLabel(stageScopeCustomizeTarget.ci, customizeCond)}
          schools={sixYearSchools}
          defaultScope={customizeCond.stage_scope}
          overrides={customizeCond.stage_scope_by_school}
          onConfirm={draft => {
            const { gi, ci } = stageScopeCustomizeTarget;
            setMeetingRequirementGroups(prev => prev.map((g, i) => i !== gi ? g : {
              ...g,
              conditions: g.conditions.map((c, j) => j !== ci ? c : { ...c, stage_scope_by_school: Object.keys(draft).length ? draft : null }),
            }));
            setStageScopeCustomizeTarget(null);
          }}
          onCancel={() => setStageScopeCustomizeTarget(null)}
        />
      )}

      {showStageScopeSummary && (
        <StageScopeSummaryModal
          cards={stageScopeCards.map(c => ({ label: c.label, defaultScope: c.cond.stage_scope, overrides: c.cond.stage_scope_by_school }))}
          schools={sixYearSchools}
          onContinue={() => { setShowStageScopeSummary(false); setStep(s => s + 1); }}
          onEdit={() => setShowStageScopeSummary(false)}
        />
      )}

      {showContactModal && (
        <TaskContactResolutionModal
          criteria={checkAudiencePayload().criteria}
          manualSchoolIds={checkAudiencePayload().manual_school_ids}
          recipientRole={recipientRole}
          onChangeRecipientRole={setRecipientRole}
          channel={channel}
          isMeetingTask={isMeetingTask}
          needsBookingLink={needsPlainBookingLink}
          meetingOverrides={meetingOverrides}
          onProceed={overrides => {
            setShowContactModal(false);
            setMeetingOverrides(overrides);
            attemptCreate({ overrides });
          }}
          onClose={() => setShowContactModal(false)}
        />
      )}

      {showMeetingResolutionModal && (
        <TaskMeetingResolutionModal
          roundId={roundContext?.round.id || null}
          advisorExclusions={advisorExclusions || {}}
          criteria={checkAudiencePayload().criteria}
          manualSchoolIds={checkAudiencePayload().manual_school_ids}
          meetingRequirements={meetingRequirementsPayload().filter(r => r.meeting_service_type && r.participant_roles.length)}
          channel={channel}
          orgUsers={orgUsers}
          onProceed={(removedIds, overrides) => {
            setExcludedSchoolIds(removedIds);
            setMeetingOverrides(overrides);
            setShowMeetingResolutionModal(false);
            attemptCreate({ excludedIds: removedIds, overrides });
          }}
          onClose={() => setShowMeetingResolutionModal(false)}
        />
      )}

      {roundConflictsModal}
      {partsSchoolId && roundState?.bySchool?.[partsSchoolId] && (
        <PartExclusionsModal roundId={roundContext.round.id} school={roundState.bySchool[partsSchoolId]} names={roundState.names || {}}
          onClose={() => setPartsSchoolId(null)}
          onSaved={res => {
            setPartsNotice(partExclusionsSavedNotice(roundState.bySchool[partsSchoolId].school_name, res));
            setPartsSchoolId(null);
            loadRoundState();
          }} />
      )}

      {participantsFallbackNotice && !selfScheduledNotice && (
        <ParticipantsFallbackNotice
          result={participantsFallbackNotice}
          onCancel={() => setParticipantsFallbackNotice(null)}
          onConfirm={() => { setParticipantsFallbackNotice(null); attemptCreate(); }}
        />
      )}

      {selfScheduledNotice && (
        <SelfScheduledNotice
          schools={selfScheduledNotice}
          onCancel={() => { setSelfScheduledNotice(null); setParticipantsFallbackNotice(null); }}
          onConfirm={() => { setSelfScheduledNotice(null); if (!participantsFallbackNotice) attemptCreate(); }}
        />
      )}

      {showNameTakenModal && (
        <TaskNameTakenModal
          name={name}
          onClose={() => {
            setShowNameTakenModal(false);
            // After the modal's focus trap has restored the previous focus.
            setTimeout(() => document.getElementById("task-name")?.focus(), 0);
          }}
        />
      )}

      {outlookLimitWarning && (
        <OutlookLimitModal
          warning={outlookLimitWarning}
          primaryLoading={submitting}
          secondaryLoading={switchingChannel}
          onConfirm={() => attemptCreate({ confirmOutlook: true })}
          onSwitchChannel={switchChannelAndCreate}
          onClose={() => setOutlookLimitWarning(null)}
          primaryLabel="המשך בכל זאת דרך Outlook"
          primaryLoadingLabel="יוצר..."
          secondaryLabel="עבור למייל רגיל (Resend) וצור"
          secondaryLoadingLabel="מעביר ערוץ..."
        />
      )}

      {showSavedAudiencesModal && audienceModalTarget && (
        <SavedAudiencesModal
          audiences={audiences}
          fieldOptions={fieldOptions}
          onClose={() => setShowSavedAudiencesModal(false)}
          onSelect={a => {
            applyAudience(a.id, audienceModalTarget.setTargetGroups);
            setEditingAudienceId(null);
            setShowSavedAudiencesModal(false);
          }}
          onEdit={a => {
            applyAudience(a.id, audienceModalTarget.setTargetGroups);
            setEditingAudienceId(a.id);
            setNewAudienceName(a.name);
            setShowSaveAudience(true);
            setShowSavedAudiencesModal(false);
          }}
          onDelete={handleDeleteAudience}
        />
      )}

      {showScheduleModal && (
        <ScheduleCriteriaModal
          value={scheduledFor}
          onChange={setScheduledFor}
          onClose={() => setShowScheduleModal(false)}
        />
      )}
    </div>
  );
}

// (ScheduleCriteriaModal now lives in its own file — see ./ScheduleCriteriaModal.jsx — reused
// as-is by PersonTaskCreateWizard.jsx.)

// Before creating a meeting task: the schools that won't get a request because every one of their
// meetings belongs to advisors who book it themselves ("יועצים שקובעים לעצמם").
function SelfScheduledNotice({ schools, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="self-scheduled-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg max-h-[80vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="self-scheduled-title" className="font-bold text-slate-800">{schools.length} בתי ספר לא יקבלו בקשה</h2>
          <p className="text-sm text-slate-600 mt-1">כל הפגישות שלהם הן של יועצים שקובעים לעצמם, לכן הם לא ייכללו במשימה.</p>
        </div>
        <ul className="flex-1 overflow-y-auto px-6 py-3 text-sm text-slate-700 list-disc pr-10">
          {schools.map(s => <li key={s.school_id}>{s.school_name}</li>)}
        </ul>
        <div className="flex justify-end gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onCancel} className="text-sm px-4 py-2 rounded-xl text-slate-500 hover:bg-slate-50">חזרה</button>
          <button type="button" onClick={onConfirm} className="btn-blue text-sm px-5 py-2">המשך ליצירת המשימה</button>
        </div>
      </div>
    </div>
  );
}
