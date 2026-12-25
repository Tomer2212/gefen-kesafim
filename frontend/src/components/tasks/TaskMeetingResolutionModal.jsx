import { useEffect, useState } from "react";
import axios from "axios";
import { ParticipantsFallbackList } from "./participantsFallback";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { MEETING_SERVICE_TYPE_LABELS, formatDateDMY } from "./taskShared";
import { DURATION_OPTIONS, formatDuration } from "./ConditionGroupsEditor";
import { SLOT_LABELS } from "../meetings/meetingCoordinatorSlots";
import { MONTH_NAMES } from "../rounds/roundsShared";

// Tags school-data writes for the school card's "תיעוד פעולות" log (backend school_activity.py).
const SURFACE_HEADERS = { headers: { "X-Client-Surface": "task_resolution" } };
const COORDINATOR_TYPE_LABELS = { gefen: "גפן", current: "שוטף" };
const DIVISION_LABELS = { tichon: "תיכון", chativa: 'חט"ב', both: 'תיכון וחט"ב' };
// The school card's "סוג שירות" choices — for a "לפי סוג שירות בכרטיס" meeting at a school whose
// card has none for the task's year.
const SERVICE_TYPE_CHOICES = ["gefen", "current", "gefen_current", "district", "takuma"];

// The school-card fields a meeting type's missing default must be saved into: the backend says
// which ones (gefen_current → the missing ones of גפן/שוטף, takuma → גפן); older responses
// without the list fall back to the type itself.
function cardTypesFor(md, field) {
  const types = md[field];
  return types && types.length ? types : [md.meeting_service_type];
}

// Fallback labels only — round 8: the backend sends a per-school school.participants.role_labels
// map (aware of stage/principal_same_person, e.g. "מנהל/ת חט\"ע" vs "מנהל/ת חט\"ב"), which is
// preferred wherever available so this file doesn't need to duplicate that logic.
const PARTICIPANT_ROLE_LABELS = { principal: "מנהל/ת", principal_chativa: 'מנהל/ת חט"ב', secretary: "מנהלנ/ית", finance_contact: "אחראי/ת כספים" };
const PARTICIPANT_ROLE_FIELDS = {
  principal: { name: "principal_name", phone: "principal_phone", email: "principal_email" },
  principal_chativa: { name: "principal_chativa_name", phone: "principal_chativa_phone", email: "principal_chativa_email" },
  secretary: { name: "secretary_name", phone: "secretary_phone", email: "secretary_email" },
  secretary_chativa: { name: "secretary_chativa_name", phone: "secretary_chativa_phone", email: "secretary_chativa_email" },
  finance_contact: { name: "finance_contact_name", phone: "finance_contact_phone", email: "finance_contact_email" },
  finance_contact_chativa: { name: "finance_contact_chativa_name", phone: "finance_contact_chativa_phone", email: "finance_contact_chativa_email" },
};
const COORDINATOR_ROLE_OPTIONS = [
  { value: "principal", label: "מנהל/ת" },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "finance_contact", label: "אחראי/ת כספים" },
];
const COORDINATOR_ROLE_OPTIONS_SHESHSHNATI = [
  { value: "principal", label: "מנהל/ת" },
  { value: "principal_chativa", label: 'מנהל/ת חט"ב' },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "secretary_chativa", label: 'מנהלנ/ית חט"ב' },
  { value: "finance_contact", label: "אחראי/ת כספים" },
  { value: "finance_contact_chativa", label: 'אחראי/ת כספים חט"ב' },
];

// Round 6 — replaces both round 5's split TaskMeetingResolutionModal (advisor/participant-name
// only) AND TaskContactResolutionModal for meeting-scheduling tasks specifically (general/
// non-meeting tasks still use TaskContactResolutionModal on its own, unchanged). Grouped by
// school (not by problem type) per the product owner's explicit spec: one expandable row per
// school with a red-X/green-check status chip, and up to N numbered problem cards inside —
// participants, coordinator, then one card per meeting-type with a missing default (advisor
// and/or duration). Deliberately BLOCKING (unlike every other resolution modal in this app,
// which lets you "continue and skip the rest") — the "צור משימה" button stays disabled until
// every school's problems are resolved-or-removed, per explicit user confirmation that this is
// an intentional deviation from the established non-blocking pattern.
//
// Cards/rows never disappear once resolved (per explicit feedback) — they stay visible with a
// green "טופל" state instead, so the manager can see everything that was fixed. Resolving the
// same underlying contact from two different problems (e.g. the principal is both a meeting
// participant AND the coordinator) auto-resolves the other one too — see the cross-resolution
// notes in handleSaveParticipant/handleSaveCoordinator.
function advisorChoiceLeaf(schoolId, key) {
  return `advisor_choice:${schoolId}:${key}`;
}

// The advisor types (gefen/current/district) of a school's "טרם הוגדר" problems, deduped across meetings.
function pendingAdvisorTypes(school) {
  return [...new Set((school.advisor_pending || []).flatMap(ap => ap.advisor_types || []))];
}

export default function TaskMeetingResolutionModal({
  criteria, manualSchoolIds, meetingRequirements, channel, academicYear, orgUsers, onProceed, onClose,
  // A task of a "סבב פגישות" — its field-day exemptions apply to the check.
  roundId = null,
  // "יועצים שקובעים לעצמם" chosen in the wizard (AdvisorExclusionsEditor).
  advisorExclusions = null,
  // taskId — "existing task" mode: re-checks an already-created task's CURRENT problems
  // (GET /tasks/{taskId}/meetings/check) instead of the wizard's transient pre-creation state,
  // used by the red-badge/notification flow for a scheduled task that got blocked because
  // something broke between creation and its scheduled send time. In this mode the bottom
  // button becomes "בדוק ושלח עכשיו" (never blocking) instead of "צור משימה", and the
  // task-only "override" actions are hidden — they have nowhere to be committed to once the
  // task already exists (only real saves to the school card, or a real access grant, make
  // sense here).
  taskId,
}) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [checking, setChecking] = useState(true);
  const [result, setResult] = useState(null); // {schools, total_schools, ok_schools}
  const [expandedIds, setExpandedIds] = useState(new Set());
  const [removedSchoolIds, setRemovedSchoolIds] = useState(new Set());
  // Uniform resolved-problem tracker across all 4 sub-kinds: `coordinator:{id}`,
  // `participant:{id}:{role}`, `advisor:{id}:{type}`, `duration:{id}:{type}` — a leaf counts as
  // resolved regardless of whether it got there via a real save or a task-only override.
  const [resolvedKeys, setResolvedKeys] = useState(new Set());
  const [meetingOverrides, setMeetingOverrides] = useState({}); // {school_id: {type: {advisor_ids, duration_minutes}}}
  const [drafts, setDrafts] = useState({}); // composite key -> draft value(s), kept after saving so the green summary can show what was entered
  const [savingKey, setSavingKey] = useState(null);
  const [saveError, setSaveError] = useState(null);
  const [retrying, setRetrying] = useState(false);
  const [retrySuccess, setRetrySuccess] = useState(false);
  // Answered advisor choices the manager reopened with "שנה" (leaf keys).
  const [changingChoices, setChangingChoices] = useState(new Set());

  const needsPhone = channel === "whatsapp_twilio";
  function roleLabel(school, role) {
    return school.participants?.role_labels?.[role] || PARTICIPANT_ROLE_LABELS[role] || role;
  }
  // A contact only really satisfies the channel's requirement once it has a name AND the
  // field that channel needs — matches the check endpoint's own criterion. Just typing a name
  // isn't enough, otherwise we'd mark something "done" that the actual send would still fail on.
  function isDraftComplete(draft) {
    return !!draft.name?.trim() && !!(needsPhone ? draft.phone?.trim() : draft.email?.trim());
  }

  function runCheck() {
    setChecking(true);
    const request = taskId
      ? axios.get(`/tasks/${taskId}/meetings/check`)
      : axios.post("/tasks/meetings/check", {
          criteria, manual_school_ids: manualSchoolIds, meeting_requirements: meetingRequirements,
          channel, academic_year: academicYear, round_id: roundId, advisor_exclusions: advisorExclusions || {},
        });
    request
      .then(r => setResult(r.data))
      .catch(() => setResult(null))
      .finally(() => setChecking(false));
  }

  useEffect(() => {
    runCheck();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleRetryNow() {
    setRetrying(true);
    setSaveError(null);
    try {
      const res = await axios.post(`/tasks/${taskId}/retry-now`);
      if (res.data?.activated) {
        setRetrySuccess(true);
        onProceed?.();
      } else {
        runCheck(); // still blocked — refresh with whatever's still wrong right now
      }
    } catch {
      setSaveError("הבדיקה החוזרת נכשלה — נסה שוב.");
    } finally {
      setRetrying(false);
    }
  }

  const resolved = key => resolvedKeys.has(key);
  const markResolved = key => setResolvedKeys(prev => new Set(prev).add(key));

  // Full, stable list of this school's problem leaves (never filtered by resolved state, so
  // cards/rows don't disappear as they get fixed) — used both for rendering and for counting
  // what's still outstanding.
  function schoolLeaves(school) {
    const leaves = [];
    if (school.participants) {
      for (const role of school.participants.roles) leaves.push(`participant:${school.school_id}:${role}`);
    }
    if (school.coordinator) leaves.push(`coordinator:${school.school_id}`);
    for (const md of school.meeting_defaults || []) {
      if (md.missing_advisor) leaves.push(`advisor:${school.school_id}:${md.meeting_service_type}`);
      if (md.missing_duration) leaves.push(`duration:${school.school_id}:${md.meeting_service_type}`);
    }
    for (const aa of school.advisor_access || []) {
      leaves.push(`access:${school.school_id}:${aa.meeting_service_type}:${aa.advisor_id}`);
    }
    if (school.coordinator_conflict) leaves.push(`conflict:${school.school_id}`);
    if (school.missing_service_type) leaves.push(`service_type:${school.school_id}`);
    for (const fd of school.missing_field_days || []) leaves.push(`field_days:${school.school_id}:${fd.meeting_service_type}`);
    for (const t of pendingAdvisorTypes(school)) leaves.push(`pending:${school.school_id}:${t}`);
    // Answered ones (the task's own / remembered by the round) are shown, but aren't problems.
    for (const q of school.advisor_choice || []) if (!q.chosen) leaves.push(advisorChoiceLeaf(school.school_id, q.key));
    return leaves;
  }
  function schoolUnresolvedCount(school) {
    return schoolLeaves(school).filter(k => !resolved(k)).length;
  }

  const schools = result?.schools || [];
  const activeSchools = schools.filter(s => !removedSchoolIds.has(s.school_id));
  const remainingSchools = activeSchools.filter(s => schoolUnresolvedCount(s) > 0);
  const allClear = !checking && result && remainingSchools.length === 0;
  const unresolvedConflictIds = activeSchools
    .filter(s => s.coordinator_conflict && !resolved(`conflict:${s.school_id}`))
    .map(s => s.school_id);
  const openAdvisorChoices = activeSchools.flatMap(s => (s.advisor_choice || [])
    .filter(q => !q.chosen && !resolved(advisorChoiceLeaf(s.school_id, q.key)))
    .map(q => ({ school: s, q })));
  const openAdvisorChoiceSchoolCount = new Set(openAdvisorChoices.map(o => o.school.school_id)).size;

  // Existing-task mode: once every visible problem is marked resolved, immediately attempt
  // the real send instead of making the manager click a button — the scheduled time has
  // already passed, so there's no reason to wait. handleRetryNow does its own live re-check
  // server-side, so this is safe even if something is still actually wrong.
  useEffect(() => {
    if (taskId && allClear && schools.length > 0 && !retrying && !retrySuccess) {
      handleRetryNow();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allClear]);

  function toggleExpanded(schoolId) {
    setExpandedIds(prev => {
      const next = new Set(prev);
      next.has(schoolId) ? next.delete(schoolId) : next.add(schoolId);
      return next;
    });
  }
  function toggleRemoved(schoolId) {
    setRemovedSchoolIds(prev => {
      const next = new Set(prev);
      next.has(schoolId) ? next.delete(schoolId) : next.add(schoolId);
      return next;
    });
  }

  // --- Participants card ---
  function participantDraft(school, role) {
    const key = `${school.school_id}:${role}`;
    if (drafts[key]) return drafts[key];
    const existing = school.participants?.contacts?.[role] || {};
    return { name: existing.name || "", phone: existing.phone || "", email: existing.email || "" };
  }
  function updateParticipantDraft(school, role, patch) {
    const key = `${school.school_id}:${role}`;
    setDrafts(prev => ({ ...prev, [key]: { ...participantDraft(school, role), ...patch } }));
  }
  async function handleSaveParticipant(school, role) {
    const draft = participantDraft(school, role);
    if (!isDraftComplete(draft)) return;
    const fields = PARTICIPANT_ROLE_FIELDS[role];
    const key = `participant:${school.school_id}:${role}`;
    setSavingKey(key);
    setSaveError(null);
    try {
      await axios.put(`/schools/${school.school_id}`, {
        name: school.school_name,
        [fields.name]: draft.name.trim(),
        [fields.phone]: draft.phone?.trim() || null,
        [fields.email]: draft.email?.trim() || null,
      }, SURFACE_HEADERS);
      markResolved(key);
      // Cross-resolve: a name + the channel field for this role also satisfies the
      // coordinator cascade directly (it tries principal/secretary/finance_contact regardless
      // of the meeting_coordinator pointer) — don't make the manager re-enter the same info.
      if (school.coordinator) markResolved(`coordinator:${school.school_id}`);
    } catch {
      setSaveError(`שמירת איש הקשר עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  // --- Coordinator card ---
  function coordinatorRoleOptions(school) {
    return school.stage === "sheshshnati" ? COORDINATOR_ROLE_OPTIONS_SHESHSHNATI : COORDINATOR_ROLE_OPTIONS;
  }
  function coordinatorDraft(school) {
    const key = `coord:${school.school_id}`;
    if (drafts[key]) return drafts[key];
    const contacts = school.coordinator?.contacts || [];
    const withName = contacts.find(c => c.name);
    const preferred = withName?.role || school.coordinator?.meeting_coordinator || COORDINATOR_ROLE_OPTIONS[0].value;
    const existing = contacts.find(c => c.role === preferred);
    return { role: preferred, name: existing?.name || "", phone: existing?.phone || "", email: existing?.email || "" };
  }
  function updateCoordinatorDraft(school, patch) {
    const key = `coord:${school.school_id}`;
    setDrafts(prev => ({ ...prev, [key]: { ...coordinatorDraft(school), ...patch } }));
  }
  function selectCoordinatorRole(school, role) {
    const contacts = school.coordinator?.contacts || [];
    const existing = contacts.find(c => c.role === role);
    const key = `coord:${school.school_id}`;
    setDrafts(prev => ({ ...prev, [key]: { role, name: existing?.name || "", phone: existing?.phone || "", email: existing?.email || "" } }));
  }
  async function handleSaveCoordinator(school) {
    const draft = coordinatorDraft(school);
    if (!isDraftComplete(draft)) return;
    const key = `coordinator:${school.school_id}`;
    setSavingKey(key);
    setSaveError(null);
    try {
      // needed_slots (from the backend's per-requirement check) is exactly the set of
      // coordination slots this school is currently missing — write the chosen contact into
      // ALL of them at once, so one save actually resolves the whole coordinator problem
      // instead of leaving other meeting-type/division slots still unresolved.
      const neededSlots = school.coordinator?.needed_slots || [];
      const coordinators = { ...(school.meeting_coordinators || {}) };
      for (const slot of neededSlots) coordinators[slot] = draft.role;
      await axios.put(`/schools/${school.school_id}`, {
        name: school.school_name,
        [`${draft.role}_name`]: draft.name.trim(),
        [`${draft.role}_phone`]: draft.phone?.trim() || null,
        [`${draft.role}_email`]: draft.email?.trim() || null,
        meeting_coordinator: draft.role,
        meeting_coordinators: coordinators,
      }, SURFACE_HEADERS);
      markResolved(key);
      // Cross-resolve the other direction: if this same role was also flagged as a missing
      // meeting participant, this save already fixed it too.
      if (school.participants?.roles?.includes(draft.role)) {
        markResolved(`participant:${school.school_id}:${draft.role}`);
      }
    } catch {
      setSaveError(`שמירת אחראי/ת תיאום הפגישות עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  // --- Meeting-defaults card (advisor / duration, each with "save to card" or "override here only") ---
  function draftValue(key, fallback) { return drafts[key] ?? fallback; }
  function setDraftValue(key, value) { setDrafts(prev => ({ ...prev, [key]: value })); }

  // יועץ מלווה "טרם הוגדר": no link can go out for that meeting until an advisor is on the card —
  // the only fix here is saving one there (no "for this meeting only").
  async function handleSavePendingAdvisor(school, advisorType) {
    const key = `pending:${school.school_id}:${advisorType}`;
    const advisorId = draftValue(key, "");
    if (!advisorId) return;
    setSavingKey(key);
    setSaveError(null);
    try {
      await axios.post(`/schools/${school.school_id}/advisors/${advisorType}`, { advisor_id: advisorId }, SURFACE_HEADERS);
      markResolved(key);
    } catch {
      setSaveError(`שמירת היועץ עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  async function handleSaveAdvisorToCard(school, type) {
    const key = `advisor:${school.school_id}:${type}`;
    const advisorId = draftValue(key, "");
    if (!advisorId) return;
    setSavingKey(key);
    setSaveError(null);
    const md = (school.meeting_defaults || []).find(m => m.meeting_service_type === type) || { meeting_service_type: type };
    try {
      for (const cardType of cardTypesFor(md, "missing_advisor_types")) {
        await axios.post(`/schools/${school.school_id}/advisors/${cardType}`, { advisor_id: advisorId }, SURFACE_HEADERS);
      }
      markResolved(key);
    } catch {
      setSaveError(`שמירת היועץ עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }
  function handleOverrideAdvisor(school, type) {
    const key = `advisor:${school.school_id}:${type}`;
    const advisorId = draftValue(key, "");
    if (!advisorId) return;
    setMeetingOverrides(prev => ({
      ...prev,
      [school.school_id]: { ...prev[school.school_id], [type]: { ...prev[school.school_id]?.[type], advisor_ids: [advisorId] } },
    }));
    markResolved(key);
  }
  // cardType = the card field to fill (e.g. "current" for a gefen_current meeting missing only
  // the שוטף length). A combined meeting has one row per missing field, so its problem counts as
  // resolved once all of them are saved (or once a total length is set for this task only).
  async function handleSaveDurationToCard(school, type, cardType) {
    const md = (school.meeting_defaults || []).find(m => m.meeting_service_type === type) || { meeting_service_type: type };
    const cardTypes = cardTypesFor(md, "missing_duration_types");
    const target = cardType || cardTypes[0];
    const key = `duration:${school.school_id}:${type}`;
    const rowKey = cardType ? `${key}:${cardType}` : key;
    const minutes = draftValue(rowKey, "");
    if (!minutes) return;
    setSavingKey(rowKey);
    setSaveError(null);
    try {
      await axios.put(`/schools/${school.school_id}/year-admin-data`, { [`meeting_duration_${target}`]: Number(minutes) }, { params: { academic_year: academicYear }, ...SURFACE_HEADERS });
      if (cardType) {
        markResolved(rowKey);
        const others = cardTypes.filter(t => t !== cardType);
        if (others.every(t => resolved(`${key}:${t}`))) markResolved(key);
      } else {
        markResolved(key);
      }
    } catch {
      setSaveError(`שמירת משך הפגישה עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }
  function handleOverrideDuration(school, type) {
    const key = `duration:${school.school_id}:${type}`;
    const minutes = draftValue(key, "");
    if (!minutes) return;
    setMeetingOverrides(prev => ({
      ...prev,
      [school.school_id]: { ...prev[school.school_id], [type]: { ...prev[school.school_id]?.[type], duration_minutes: Number(minutes) } },
    }));
    markResolved(key);
  }

  // --- Advisor-access card — the manually-picked advisor for this meeting requirement can't
  // reach the school's card. Fix is always "grant access" (temporary, spanning the exact
  // scheduling window already set for this requirement — the actual meeting date isn't known
  // until the school books a slot later via the emailed link — or permanent); no "override
  // this task only" alternative makes sense here the way it does for advisor/duration defaults.
  async function handleGrantAccess(school, aa, permanent) {
    const key = `access:${school.school_id}:${aa.meeting_service_type}:${aa.advisor_id}`;
    setSavingKey(key);
    setSaveError(null);
    try {
      if (permanent) {
        await axios.post(`/schools/${school.school_id}/advisors`, { advisor_id: aa.advisor_id });
      } else {
        await axios.post(`/schools/${school.school_id}/advisors/${aa.advisor_id}/grant-temp-access`, {
          starts_at: `${aa.date_from}T00:00:00.000Z`,
          expires_at: `${aa.date_to}T23:59:59.000Z`,
          source: "task_meeting_requirement",
        });
      }
      markResolved(key);
    } catch {
      setSaveError(`הענקת הגישה עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  // --- "לפי סוג שירות בכרטיס" at a school whose card has no service type for the task's year ---
  // Saved to the card (logged in its "תיעוד פעולות"), then the check re-runs: the chosen type
  // may surface problems of its own, e.g. no advisor of that type on the card yet.
  async function handleSaveServiceType(school) {
    const key = `service_type:${school.school_id}`;
    const value = draftValue(key, "");
    if (!value) return;
    setSavingKey(key);
    setSaveError(null);
    try {
      await axios.put(`/schools/${school.school_id}/year-admin-data`, { service_type: value }, { params: { academic_year: academicYear }, ...SURFACE_HEADERS });
      markResolved(key);
      runCheck();
    } catch {
      setSaveError(`שמירת סוג השירות עבור ${school.school_name} נכשלה — נסה שוב.`);
    } finally {
      setSavingKey(null);
    }
  }

  // --- Combined "גפן+שוטף" meeting whose גפן and שוטף coordinators are different people ---
  async function chooseCoordinator(schoolIds, coordinatorType) {
    setSaveError(null);
    if (taskId) {
      setSavingKey(`conflict:${schoolIds.join(",")}`);
      try {
        for (const schoolId of schoolIds) {
          await axios.patch(`/tasks/${taskId}/meeting-overrides/${schoolId}`, {
            meeting_service_type: "gefen_current", coordinator_type: coordinatorType,
          });
        }
      } catch {
        setSaveError("שמירת הבחירה נכשלה — נסה שוב.");
        setSavingKey(null);
        return;
      }
      setSavingKey(null);
    } else {
      setMeetingOverrides(prev => {
        const next = { ...prev };
        for (const schoolId of schoolIds) {
          next[schoolId] = { ...next[schoolId], gefen_current: { ...next[schoolId]?.gefen_current, coordinator_type: coordinatorType } };
        }
        return next;
      });
    }
    for (const schoolId of schoolIds) setDraftValue(`conflict:${schoolId}`, coordinatorType);
    setResolvedKeys(prev => {
      const next = new Set(prev);
      for (const schoolId of schoolIds) next.add(`conflict:${schoolId}`);
      return next;
    });
  }

  // --- Several card advisors of one type: which of them the meeting is for ---
  // items: [{school, q}]; pickedIds: null = all of each question's own advisors.
  async function chooseAdvisors(items, pickedIds) {
    setSaveError(null);
    const picks = items.map(({ school, q }) => ({ schoolId: school.school_id, key: q.key, ids: pickedIds || q.advisor_ids }));
    if (taskId) {
      setSavingKey("advisor_choice");
      try {
        for (const p of picks) {
          await axios.patch(`/tasks/${taskId}/meeting-overrides/${p.schoolId}`, { advisor_choice_key: p.key, advisor_ids: p.ids });
        }
      } catch {
        setSaveError("שמירת בחירת היועץ נכשלה — נסה שוב.");
        setSavingKey(null);
        return;
      }
      setSavingKey(null);
    } else {
      setMeetingOverrides(prev => {
        const next = { ...prev };
        for (const p of picks) {
          next[p.schoolId] = { ...next[p.schoolId], advisor_choices: { ...next[p.schoolId]?.advisor_choices, [p.key]: p.ids } };
        }
        return next;
      });
    }
    setDrafts(prev => {
      const next = { ...prev };
      for (const p of picks) next[advisorChoiceLeaf(p.schoolId, p.key)] = p.ids;
      return next;
    });
    setResolvedKeys(prev => {
      const next = new Set(prev);
      for (const p of picks) next.add(advisorChoiceLeaf(p.schoolId, p.key));
      return next;
    });
    setChangingChoices(prev => {
      const next = new Set(prev);
      for (const p of picks) next.delete(advisorChoiceLeaf(p.schoolId, p.key));
      return next;
    });
  }
  // Other still-open questions with exactly the same advisors — offered the same answer in one click.
  function similarOpenChoices(school, q) {
    const ids = [...q.advisor_ids].sort().join(",");
    return openAdvisorChoices.filter(o => o.q.part === q.part && [...o.q.advisor_ids].sort().join(",") === ids
      && !(o.school.school_id === school.school_id && o.q.key === q.key));
  }
  function advisorNames(q, ids) {
    return ids.map(id => q.advisors?.find(a => a.id === id)?.name || orgUsers?.find(u => u.id === id)?.full_name || "").filter(Boolean).join(", ");
  }
  function describeChoice(q, ids) {
    return ids.length === q.advisor_ids.length && ids.length > 1
      ? `כלל היועצים המלווים (${advisorNames(q, ids)})`
      : advisorNames(q, ids);
  }
  function choicePartLabel(q) {
    return `${q.part_label}${q.stage_scope && DIVISION_LABELS[q.stage_scope] ? ` — ${DIVISION_LABELS[q.stage_scope]}` : ""}`;
  }

  async function handleExport() {
    const rows = [];
    for (const school of remainingSchools) {
      if (school.participants) {
        for (const role of school.participants.roles) {
          if (!resolved(`participant:${school.school_id}:${role}`)) {
            rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "participant", detail: roleLabel(school, role) });
          }
        }
      }
      if (school.coordinator && !resolved(`coordinator:${school.school_id}`)) {
        rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "coordinator" });
      }
      for (const md of school.meeting_defaults || []) {
        if (md.missing_advisor && !resolved(`advisor:${school.school_id}:${md.meeting_service_type}`)) {
          rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "advisor", detail: md.meeting_service_type });
        }
        if (md.missing_duration && !resolved(`duration:${school.school_id}:${md.meeting_service_type}`)) {
          rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "duration", detail: md.meeting_service_type });
        }
      }
      if (school.coordinator_conflict && !resolved(`conflict:${school.school_id}`)) {
        rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "coordinator_conflict" });
      }
      for (const t of pendingAdvisorTypes(school)) {
        if (!resolved(`pending:${school.school_id}:${t}`)) {
          rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "advisor_pending", detail: t });
        }
      }
      for (const fd of school.missing_field_days || []) {
        if (!resolved(`field_days:${school.school_id}:${fd.meeting_service_type}`)) {
          rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "missing_field_days", detail: fd.meeting_service_type });
        }
      }
      if (school.missing_service_type && !resolved(`service_type:${school.school_id}`)) {
        rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "missing_service_type" });
      }
      for (const q of school.advisor_choice || []) {
        if (!q.chosen && !resolved(advisorChoiceLeaf(school.school_id, q.key))) {
          rows.push({ school_id: school.school_id, school_name: school.school_name, symbol: school.symbol, authority: school.authority, kind: "advisor_choice", detail: `${choicePartLabel(q)}: ${advisorNames(q, q.advisor_ids)}` });
        }
      }
    }
    const res = await axios.post("/tasks/meetings/export-missing", { rows }, { responseType: "blob" });
    const url = URL.createObjectURL(new Blob([res.data]));
    const a = document.createElement("a");
    a.href = url;
    a.download = "בתי_ספר_עם_בעיות_תיאום_פגישה.xlsx";
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="meeting-resolution-title"
        onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl max-h-[85vh] flex flex-col"
      >
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="meeting-resolution-title" className="font-bold text-slate-800">חסרות הגדרות להשלמת המשימה</h2>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-2 text-sm">
          {!checking && result?.self_scheduled?.length > 0 && (
            <p className="text-violet-800 bg-violet-50 rounded-lg px-3 py-2">
              {result.self_scheduled.length} בתי ספר לא יקבלו בקשה — כל הפגישות שלהם הן של יועצים שקובעים לעצמם
              {` (${result.self_scheduled.slice(0, 8).map(s => s.school_name).join(", ")}${result.self_scheduled.length > 8 ? "..." : ""}).`}
            </p>
          )}
          {!checking && result?.participants_fallback?.length > 0 && (
            <div className="bg-slate-50 rounded-lg px-3 py-2 space-y-1">
              <p className="text-slate-700">לתשומת לב (לא חוסם): בתי ספר בלי משתתפים קבועים בכרטיס יוזמנו לפי עדיפות 2.</p>
              <ParticipantsFallbackList groups={result.participants_fallback} />
            </div>
          )}
          {checking ? (
            <p role="status" className="text-slate-500">בודק...</p>
          ) : !result ? (
            <p role="alert" className="text-red-600">הבדיקה נכשלה — נסה שוב.</p>
          ) : result.round_problems?.length > 0 ? (
            <div role="alert" className="text-red-700 bg-red-50 rounded-lg px-3 py-2">
              המשימה לא נשלחה כי היא חורגת מהגדרות הסבב שלה:
              <ul className="list-disc pr-5">{result.round_problems.map(p => <li key={p}>{p}</li>)}</ul>
              ההחלטה מה לעשות נעשית במסך הסבב, בפס "בעיות" (או בפתיחת הסבב מחדש).
            </div>
          ) : schools.length === 0 ? (
            <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">כל בתי הספר מוכנים ליצירת המשימה ✓</p>
          ) : (
            <>
              <p className="text-slate-600 mb-2">
                {allClear ? (
                  <span className="text-emerald-700">כל הבעיות טופלו או הוסרו — ניתן להמשיך ✓</span>
                ) : (
                  <>לבתי הספר הבאים חסרות הגדרות להשלמת המשימה: <b className="text-slate-800">{remainingSchools.length}</b> נותרו לטיפול.</>
                )}
              </p>

              {unresolvedConflictIds.length > 1 && (
                <div className="flex items-center gap-1.5 flex-wrap bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
                  <span className="text-xs text-slate-700">
                    ל-<b>{unresolvedConflictIds.length}</b> בתי ספר יש אחראי/ת תיאום שונה לגפן ולשוטף. לכולם:
                  </span>
                  {["gefen", "current"].map(type => (
                    <button key={type} type="button" disabled={!!savingKey} onClick={() => chooseCoordinator(unresolvedConflictIds, type)}
                      className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                      שלח לאחראי/ת התיאום של {COORDINATOR_TYPE_LABELS[type]}
                    </button>
                  ))}
                </div>
              )}

              {openAdvisorChoiceSchoolCount > 1 && (
                <div className="flex items-center gap-1.5 flex-wrap bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
                  <span className="text-xs text-slate-700">
                    ל-<b>{openAdvisorChoiceSchoolCount}</b> בתי ספר מוגדר יותר מיועץ מלווה אחד מאותו סוג, וצריך לבחור עבור מי לקבוע את הפגישה. לכולם:
                  </span>
                  <button type="button" disabled={!!savingKey} onClick={() => chooseAdvisors(openAdvisorChoices, null)}
                    className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                    כלל היועצים המלווים — פגישה אחת עם כולם
                  </button>
                  <span className="text-xs text-slate-500">(או בחרו יועץ לכל בית ספר בנפרד, למטה)</span>
                </div>
              )}

              {schools.map(school => {
                const isRemoved = removedSchoolIds.has(school.school_id);
                const unresolvedCount = schoolUnresolvedCount(school);
                const isClear = isRemoved || unresolvedCount === 0;
                const isExpanded = expandedIds.has(school.school_id);
                let cardCounter = 0;
                return (
                  <div key={school.school_id} className={`border rounded-xl ${isRemoved ? "border-slate-100 bg-slate-50 opacity-60" : isClear ? "border-emerald-200 bg-emerald-50/40" : "border-amber-200 bg-amber-50/40"}`}>
                    <button
                      type="button"
                      onClick={() => toggleExpanded(school.school_id)}
                      className="w-full flex items-center justify-between gap-2 px-3 py-2.5 text-right"
                      aria-expanded={isExpanded}
                    >
                      <span className="flex items-center gap-2 text-sm">
                        <span aria-hidden="true" className={`inline-flex items-center justify-center w-5 h-5 rounded-full text-xs font-bold ${isClear ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-600"}`}>
                          {isClear ? "✓" : "✕"}
                        </span>
                        <b className="text-slate-800">{school.school_name}</b>
                        {school.symbol && <bdi className="text-slate-400 text-xs">({school.symbol})</bdi>}
                        {school.authority && <span className="text-slate-400 text-xs">· {school.authority}</span>}
                        {!isClear && !isRemoved && <span className="text-xs text-amber-700">— {unresolvedCount} בעיות</span>}
                        {school.opted_out && <span className="text-xs text-slate-500 bg-slate-100 rounded-full px-2 py-0.5">הוסר מרשימת תפוצה</span>}
                        {school.capacity_short && <span className="text-xs text-slate-500 bg-slate-100 rounded-full px-2 py-0.5">ליועץ חסר זמן</span>}
                      </span>
                      {!taskId && (
                        <span className="flex items-center gap-2">
                          <span
                            role="button" tabIndex={0}
                            onClick={e => { e.stopPropagation(); toggleRemoved(school.school_id); }}
                            onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.stopPropagation(); toggleRemoved(school.school_id); } }}
                            className="text-xs text-slate-400 hover:text-red-600 whitespace-nowrap"
                          >
                            {isRemoved ? "בטל הסרה" : "הסר מהמשימה"}
                          </span>
                        </span>
                      )}
                    </button>

                    {isExpanded && !isRemoved && (
                      <div className="px-3 pb-3 space-y-2.5">
                        {school.opted_out && (
                          <div className="bg-slate-50 rounded-lg border border-slate-200 p-3">
                            <p className="text-xs text-slate-600">
                              <b>לתשומת לב:</b> בית ספר זה ביקש הסרה מרשימת התפוצה ({school.opted_out.email}) ולא יקבל את ההודעה, עד ששדה "סטטוס לקוח" שלו יהפוך ל"פעיל". זו הערה בלבד ואינה חוסמת את יצירת המשימה.
                            </p>
                          </div>
                        )}
                        {school.capacity_short && (
                          <div className="bg-slate-50 rounded-lg border border-slate-200 p-3 space-y-1">
                            {school.capacity_short.map(c => (
                              <p key={`${c.advisor_id}|${c.month}|${c.kind}`} className="text-xs text-slate-600">
                                <b>לתשומת לב:</b> ל{c.advisor_name || "יועץ"} חסר זמן ב{MONTH_NAMES[c.month] || c.month}{c.kind === "physical" ? " (פגישות פיזיות)" : ""}. הבקשה לבית הספר הזה לא תישלח עד שתאשרו בלוח הסבב, באזור "שעות ליועצים". זו הערה בלבד ואינה חוסמת את יצירת המשימה.
                              </p>
                            ))}
                          </div>
                        )}
                        {school.card_participant_missing && (
                          <div className="bg-slate-50 rounded-lg border border-slate-200 p-3 space-y-1">
                            {school.card_participant_missing.map(name => (
                              <p key={name} className="text-xs text-slate-600">
                                <b>לתשומת לב:</b> {name} מוגדר/ת כמשתתף/ת קבוע/ה בתוכנית העבודה, אבל כבר לא מופיע/ה באנשי הקשר של הכרטיס, ולכן לא יוזמן/תוזמן. אפשר לעדכן בכרטיס בית הספר, בתוכנית העבודה. זו הערה בלבד ואינה חוסמת את יצירת המשימה.
                              </p>
                            ))}
                          </div>
                        )}
                        {school.coordinator_missing_contact && (
                          <div className="bg-slate-50 rounded-lg border border-slate-200 p-3 space-y-1">
                            {school.coordinator_missing_contact.map(c => (
                              <p key={c.label} className="text-xs text-slate-600">
                                <b>לתשומת לב:</b> ל{c.label} ({c.name}) אין {needsPhone ? "טלפון" : "מייל"}. הוא/היא יוזמן/תוזמן לפגישה אך לא יקבל/תקבל תזכורת. ניתן להשלים בכרטיס בית הספר, תחת "אנשי קשר נוספים". זו הערה בלבד ואינה חוסמת את יצירת המשימה.
                              </p>
                            ))}
                          </div>
                        )}
                        {school.participants && (() => {
                          cardCounter += 1;
                          const n = cardCounter;
                          return (
                            <div className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> חסרים פרטי קשר של אנשי קשר שזומנו לפגישה ({school.participants.roles.map(r => roleLabel(school, r)).join(", ")}) — יש למלא שם ו{needsPhone ? "טלפון" : "מייל"} (חובה) לכל אחד:
                              </p>
                              {school.participants.roles.map(role => {
                                const draft = participantDraft(school, role);
                                const key = `participant:${school.school_id}:${role}`;
                                const saving = savingKey === key;
                                const done = resolved(key);
                                if (done) {
                                  return (
                                    <div key={role} className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                                      <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                      <span className="text-xs text-emerald-800">{roleLabel(school, role)}: {draft.name} — טופל</span>
                                    </div>
                                  );
                                }
                                return (
                                  <div key={role} className="flex items-center gap-1.5 flex-wrap">
                                    <span className="text-xs font-medium text-slate-600 w-20">{roleLabel(school, role)}</span>
                                    <label className="sr-only" htmlFor={`${key}-name`}>שם</label>
                                    <input id={`${key}-name`} placeholder="שם" value={draft.name} onChange={e => updateParticipantDraft(school, role, { name: e.target.value })}
                                      className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-28" />
                                    <label className="sr-only" htmlFor={`${key}-phone`}>טלפון</label>
                                    <input id={`${key}-phone`} placeholder="טלפון" value={draft.phone} onChange={e => updateParticipantDraft(school, role, { phone: e.target.value })}
                                      className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-24" />
                                    <label className="sr-only" htmlFor={`${key}-email`}>מייל</label>
                                    <input id={`${key}-email`} placeholder="מייל" value={draft.email} onChange={e => updateParticipantDraft(school, role, { email: e.target.value })}
                                      className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-36" />
                                    <button type="button" onClick={() => handleSaveParticipant(school, role)} disabled={saving || !isDraftComplete(draft)}
                                      className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                      {saving ? "שומר..." : "שמור"}
                                    </button>
                                  </div>
                                );
                              })}
                            </div>
                          );
                        })()}

                        {school.coordinator && (() => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const draft = coordinatorDraft(school);
                          const key = `coordinator:${school.school_id}`;
                          const saving = savingKey === key;
                          const done = resolved(key);
                          if (done) {
                            return (
                              <div className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> {coordinatorRoleOptions(school).find(r => r.value === draft.role)?.label} ({draft.name}) — הוגדר/ה כאחראי/ת תיאום פגישות</span>
                              </div>
                            );
                          }
                          return (
                            <div className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> נבחרה התקשרות ב{needsPhone ? "וואטסאפ" : "מייל"} אך לבית הספר אין אחראי/ת תיאום פגישות עם {needsPhone ? "טלפון" : "מייל"} תקין
                                {school.coordinator?.needed_slots?.length > 0 && (
                                  <> עבור: <b>{school.coordinator.needed_slots.map(s => SLOT_LABELS[s] || s).join(", ")}</b></>
                                )} — הגדר/י כעת:
                              </p>
                              <div className="flex items-center gap-1.5 flex-wrap">
                                <label className="sr-only" htmlFor={`${key}-role`}>תפקיד</label>
                                <select id={`${key}-role`} value={draft.role} onChange={e => selectCoordinatorRole(school, e.target.value)}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                                  {coordinatorRoleOptions(school).map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
                                </select>
                                <label className="sr-only" htmlFor={`${key}-name`}>שם</label>
                                <input id={`${key}-name`} placeholder="שם" value={draft.name} onChange={e => updateCoordinatorDraft(school, { name: e.target.value })}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-28" />
                                <label className="sr-only" htmlFor={`${key}-phone`}>טלפון</label>
                                <input id={`${key}-phone`} placeholder="טלפון" value={draft.phone} onChange={e => updateCoordinatorDraft(school, { phone: e.target.value })}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-24" />
                                <label className="sr-only" htmlFor={`${key}-email`}>מייל</label>
                                <input id={`${key}-email`} placeholder="מייל" value={draft.email} onChange={e => updateCoordinatorDraft(school, { email: e.target.value })}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 w-36" />
                                <button type="button" onClick={() => handleSaveCoordinator(school)} disabled={saving || !isDraftComplete(draft)}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                  {saving ? "שומר..." : "שמור"}
                                </button>
                              </div>
                            </div>
                          );
                        })()}

                        {pendingAdvisorTypes(school).map(advisorType => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const key = `pending:${school.school_id}:${advisorType}`;
                          const typeLabel = MEETING_SERVICE_TYPE_LABELS[advisorType] || advisorType;
                          if (resolved(key)) {
                            return (
                              <div key={key} className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> נשמר בכרטיס יועץ מלווה [{typeLabel}]</span>
                              </div>
                            );
                          }
                          return (
                            <div key={key} className="bg-white rounded-lg border border-orange-200 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> היועץ המלווה [{typeLabel}] של בית הספר טרם הוגדר. הקישור לקביעת פגישה מציג את היומן של היועץ, ולכן אי אפשר לשלוח אותו עד שיוגדר יועץ.
                                בחרו יועץ — הוא יישמר בכרטיס בית הספר — או הסירו את בית הספר מהמשימה.
                              </p>
                              <div className="flex items-center gap-1.5 flex-wrap">
                                <label className="sr-only" htmlFor={`${key}-select`}>יועץ מלווה {typeLabel}</label>
                                <select id={`${key}-select`} value={draftValue(key, "")} onChange={e => setDraftValue(key, e.target.value)}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white min-w-[9rem]">
                                  <option value="" disabled>בחר יועץ...</option>
                                  {orgUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                                </select>
                                <button type="button" onClick={() => handleSavePendingAdvisor(school, advisorType)} disabled={savingKey === key || !draftValue(key, "")}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                  {savingKey === key ? "שומר..." : "שמור בכרטיס בית הספר"}
                                </button>
                              </div>
                            </div>
                          );
                        })}

                        {(school.missing_field_days || []).map(fd => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const key = `field_days:${school.school_id}:${fd.meeting_service_type}`;
                          if (resolved(key)) {
                            return (
                              <div key={key} className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> נבדק שוב — יש עכשיו ימי שטח</span>
                              </div>
                            );
                          }
                          return (
                            <div key={key} className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> הפגישה ({MEETING_SERVICE_TYPE_LABELS[fd.meeting_service_type] || fd.meeting_service_type}) פיזית ומוצעת רק בימי השטח של היועץ, אבל אין ליועץ של בית הספר יום שטח בטווח התאריכים.
                                הוסיפו ימי שטח בדף הסבב (באזור "ימי שטח") ולחצו "בדוק שוב", או הסירו את בית הספר מהמשימה.
                              </p>
                              <button type="button" onClick={runCheck}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                                בדוק שוב
                              </button>
                            </div>
                          );
                        })}

                        {school.missing_service_type && (() => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const key = `service_type:${school.school_id}`;
                          const saving = savingKey === key;
                          if (resolved(key)) {
                            return (
                              <div className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> נשמר בכרטיס סוג שירות: {MEETING_SERVICE_TYPE_LABELS[draftValue(key, "")]}</span>
                              </div>
                            );
                          }
                          return (
                            <div className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> הפגישה נקבעת לפי סוג השירות בכרטיס בית הספר, אבל בכרטיס לא הוגדר סוג שירות לשנת {academicYear}. בחרו סוג שירות — הוא יישמר בכרטיס בית הספר.
                              </p>
                              <div className="flex items-center gap-1.5 flex-wrap">
                                <label className="sr-only" htmlFor={`${key}-select`}>סוג שירות</label>
                                <select id={`${key}-select`} value={draftValue(key, "")} onChange={e => setDraftValue(key, e.target.value)}
                                  className="text-xs border border-amber-300 rounded-lg px-2 py-1.5">
                                  <option value="">בחר סוג שירות</option>
                                  {SERVICE_TYPE_CHOICES.map(t => <option key={t} value={t}>{MEETING_SERVICE_TYPE_LABELS[t]}</option>)}
                                </select>
                                <button type="button" onClick={() => handleSaveServiceType(school)} disabled={saving || !draftValue(key, "")}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                  {saving ? "שומר..." : "שמור בכרטיס"}
                                </button>
                              </div>
                            </div>
                          );
                        })()}

                        {(school.meeting_defaults || []).map(md => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const typeLabel = MEETING_SERVICE_TYPE_LABELS[md.meeting_service_type] || md.meeting_service_type;
                          const missingParts = [md.missing_advisor && "יועץ מלווה", md.missing_duration && "זמן פגישה"].filter(Boolean).join(" ו");
                          const advisorKey = `advisor:${school.school_id}:${md.meeting_service_type}`;
                          const durationKey = `duration:${school.school_id}:${md.meeting_service_type}`;
                          const advisorDone = md.missing_advisor && resolved(advisorKey);
                          const durationDone = md.missing_duration && resolved(durationKey);
                          // A combined meeting names which side is missing ("יועץ מלווה [שוטף]").
                          const isCombined = md.meeting_service_type === "gefen_current";
                          const advisorLabel = isCombined
                            ? cardTypesFor(md, "missing_advisor_types").map(t => MEETING_SERVICE_TYPE_LABELS[t]).join(" + ")
                            : typeLabel;
                          return (
                            <div key={md.meeting_service_type} className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> ביקשת לזמן פגישת {typeLabel} המבוססת על {missingParts} — שדות ריקים בכרטיס בית הספר. לכל שדה חסר: השלמה קבועה בכרטיס, או קביעה נקודתית למשימה זו בלבד:
                              </p>
                              {md.missing_advisor && (advisorDone ? (
                                <div className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                                  <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                  <span className="text-xs text-emerald-800">יועץ מלווה [{advisorLabel}] — טופל</span>
                                </div>
                              ) : (
                                <div className="flex items-center gap-1.5 flex-wrap">
                                  <span className="text-xs font-medium text-slate-600 w-24">יועץ מלווה [{advisorLabel}]</span>
                                  <select
                                    value={draftValue(advisorKey, "")}
                                    onChange={e => setDraftValue(advisorKey, e.target.value)}
                                    className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white min-w-[9rem]"
                                  >
                                    <option value="" disabled>בחר יועץ...</option>
                                    {orgUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                                  </select>
                                  <button type="button" onClick={() => handleSaveAdvisorToCard(school, md.meeting_service_type)} disabled={savingKey === advisorKey || !draftValue(advisorKey, "")}
                                    className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                    {savingKey === advisorKey ? "שומר..." : "שמור בכרטיס בית הספר"}
                                  </button>
                                  {!taskId && (
                                    <button type="button" onClick={() => handleOverrideAdvisor(school, md.meeting_service_type)} disabled={!draftValue(advisorKey, "")}
                                      className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                                      קבע יועץ לפגישה זו בלבד
                                    </button>
                                  )}
                                </div>
                              ))}
                              {md.missing_duration && (durationDone ? (
                                <div className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                                  <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                  <span className="text-xs text-emerald-800">זמן פגישה [{typeLabel}] — טופל</span>
                                </div>
                              ) : isCombined ? (
                                <div className="space-y-1.5">
                                  {cardTypesFor(md, "missing_duration_types").map(cardType => {
                                    const rowKey = `${durationKey}:${cardType}`;
                                    const cardLabel = MEETING_SERVICE_TYPE_LABELS[cardType];
                                    if (resolved(rowKey)) {
                                      return (
                                        <div key={cardType} className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                                          <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                          <span className="text-xs text-emerald-800">זמן פגישה [{cardLabel}] נשמר בכרטיס</span>
                                        </div>
                                      );
                                    }
                                    return (
                                      <div key={cardType} className="flex items-center gap-1.5 flex-wrap">
                                        <label htmlFor={`${rowKey}-select`} className="text-xs font-medium text-slate-600 w-24">זמן פגישה [{cardLabel}]</label>
                                        <select id={`${rowKey}-select`}
                                          value={draftValue(rowKey, "")}
                                          onChange={e => setDraftValue(rowKey, e.target.value)}
                                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white"
                                        >
                                          <option value="" disabled>בחר משך...</option>
                                          {DURATION_OPTIONS.map(m => <option key={m} value={m}>{formatDuration(m)}</option>)}
                                        </select>
                                        <button type="button" onClick={() => handleSaveDurationToCard(school, md.meeting_service_type, cardType)} disabled={savingKey === rowKey || !draftValue(rowKey, "")}
                                          className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                          {savingKey === rowKey ? "שומר..." : "שמור בכרטיס בית הספר"}
                                        </button>
                                      </div>
                                    );
                                  })}
                                  {!taskId && (
                                    <div className="flex items-center gap-1.5 flex-wrap">
                                      <label htmlFor={`${durationKey}-total`} className="text-xs font-medium text-slate-600 w-24">או: משך כולל לפגישה זו</label>
                                      <select id={`${durationKey}-total`}
                                        value={draftValue(durationKey, "")}
                                        onChange={e => setDraftValue(durationKey, e.target.value)}
                                        className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white"
                                      >
                                        <option value="" disabled>בחר משך...</option>
                                        {DURATION_OPTIONS.map(m => <option key={m} value={m}>{formatDuration(m)}</option>)}
                                      </select>
                                      <button type="button" onClick={() => handleOverrideDuration(school, md.meeting_service_type)} disabled={!draftValue(durationKey, "")}
                                        className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                                        קבע משך לפגישה זו בלבד
                                      </button>
                                    </div>
                                  )}
                                </div>
                              ) : (
                                <div className="flex items-center gap-1.5 flex-wrap">
                                  <span className="text-xs font-medium text-slate-600 w-24">זמן פגישה [{typeLabel}]</span>
                                  <select
                                    value={draftValue(durationKey, "")}
                                    onChange={e => setDraftValue(durationKey, e.target.value)}
                                    className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white"
                                  >
                                    <option value="" disabled>בחר משך...</option>
                                    {DURATION_OPTIONS.map(m => <option key={m} value={m}>{formatDuration(m)}</option>)}
                                  </select>
                                  <button type="button" onClick={() => handleSaveDurationToCard(school, md.meeting_service_type)} disabled={savingKey === durationKey || !draftValue(durationKey, "")}
                                    className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                    {savingKey === durationKey ? "שומר..." : "שמור בכרטיס בית הספר"}
                                  </button>
                                  {!taskId && (
                                    <button type="button" onClick={() => handleOverrideDuration(school, md.meeting_service_type)} disabled={!draftValue(durationKey, "")}
                                      className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                                      קבע משך לפגישה זו בלבד
                                    </button>
                                  )}
                                </div>
                              ))}
                            </div>
                          );
                        })}

                        {(school.advisor_access || []).map(aa => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const typeLabel = MEETING_SERVICE_TYPE_LABELS[aa.meeting_service_type] || aa.meeting_service_type;
                          const advisorName = orgUsers.find(u => u.id === aa.advisor_id)?.full_name
                            || orgUsers.find(u => u.id === aa.advisor_id)?.email || "היועץ שנבחר";
                          const key = `access:${school.school_id}:${aa.meeting_service_type}:${aa.advisor_id}`;
                          const saving = savingKey === key;
                          const done = resolved(key);
                          if (done) {
                            return (
                              <div key={key} className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> גישה עבור {advisorName} [{typeLabel}] — הוענקה</span>
                              </div>
                            );
                          }
                          return (
                            <div key={key} className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> ל{advisorName}, שנבחר/ה כיועץ/ת מבצע/ת לפגישת {typeLabel}, אין גישה לבית הספר:
                              </p>
                              <div className="flex items-center gap-1.5 flex-wrap">
                                <span className="text-xs font-medium text-slate-600">הענק גישה:</span>
                                <button type="button" disabled={saving} onClick={() => handleGrantAccess(school, aa, false)}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                  {saving ? "מעניק..." : `זמנית (${formatDateDMY(aa.date_from)}–${formatDateDMY(aa.date_to)})`}
                                </button>
                                <button type="button" disabled={saving} onClick={() => handleGrantAccess(school, aa, true)}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                                  לצמיתות
                                </button>
                              </div>
                            </div>
                          );
                        })}

                        {school.coordinator_conflict && (() => {
                          cardCounter += 1;
                          const n = cardCounter;
                          const key = `conflict:${school.school_id}`;
                          const chosen = draftValue(key, "");
                          const saving = savingKey === key;
                          if (resolved(key)) {
                            return (
                              <div className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 flex items-center gap-2">
                                <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                <span className="text-xs text-emerald-800"><b>בעיה {n}:</b> בקשת התיאום לפגישת גפן+שוטף תישלח לאחראי/ת התיאום של {COORDINATOR_TYPE_LABELS[chosen] || ""}</span>
                              </div>
                            );
                          }
                          return (
                            <div className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                <b>בעיה {n}:</b> לפגישת גפן+שוטף נשלחת בקשת תיאום אחת, אבל לגפן ולשוטף מוגדרים בבית הספר אחראי/ות תיאום שונים. למי לשלוח?
                              </p>
                              {school.coordinator_conflict.scopes.map((sc, i) => (
                                <p key={i} className="text-xs text-slate-600">
                                  {sc.stage_scope && DIVISION_LABELS[sc.stage_scope] && <b>{DIVISION_LABELS[sc.stage_scope]}: </b>}
                                  גפן — {sc.gefen.name} (<bdi>{sc.gefen.email}</bdi>) · שוטף — {sc.current.name} (<bdi>{sc.current.email}</bdi>)
                                </p>
                              ))}
                              <div className="flex items-center gap-1.5 flex-wrap">
                                {["gefen", "current"].map(type => (
                                  <button key={type} type="button" disabled={saving} onClick={() => chooseCoordinator([school.school_id], type)}
                                    className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                    שלח לאחראי/ת התיאום של {COORDINATOR_TYPE_LABELS[type]} ({school.coordinator_conflict.scopes[0][type].name})
                                  </button>
                                ))}
                              </div>
                            </div>
                          );
                        })()}

                        {(school.advisor_choice || []).map(q => {
                          const key = advisorChoiceLeaf(school.school_id, q.key);
                          const isProblem = !q.chosen;
                          const n = isProblem ? (cardCounter += 1) : null;
                          const picked = draftValue(key, null) || q.chosen;
                          const saving = savingKey === "advisor_choice";
                          const answered = (isProblem ? resolved(key) : true) && !changingChoices.has(key);
                          if (answered) {
                            const similar = similarOpenChoices(school, q);
                            return (
                              <div key={key} className="bg-emerald-50 border border-emerald-200 rounded-lg p-3 space-y-1.5">
                                <div className="flex items-center gap-2 flex-wrap">
                                  <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                                  <span className="text-xs text-emerald-800">
                                    {n && <b>בעיה {n}: </b>}
                                    פגישת {choicePartLabel(q)} תיקבע עבור: <b>{describeChoice(q, picked || [])}</b>
                                    {!draftValue(key, null) && q.from_round && " (נבחר קודם בסבב)"}
                                    {!draftValue(key, null) && q.from_filter && " (לפי הסינון של המשימה)"}
                                  </span>
                                  <button type="button" disabled={saving}
                                    onClick={() => setChangingChoices(prev => new Set(prev).add(key))}
                                    className="text-xs text-blue-600 hover:underline disabled:opacity-50">
                                    שנה
                                  </button>
                                </div>
                                {similar.length > 0 && picked && (
                                  <button type="button" disabled={saving}
                                    onClick={() => chooseAdvisors(similar, picked.length === q.advisor_ids.length ? null : picked)}
                                    className="text-xs px-2.5 py-1 rounded-lg font-medium bg-white border border-emerald-300 text-emerald-800 hover:bg-emerald-100 disabled:opacity-50">
                                    החל את אותה בחירה גם על עוד {similar.length} {similar.length === 1 ? "בית ספר" : "בתי ספר"} עם אותם יועצים
                                  </button>
                                )}
                              </div>
                            );
                          }
                          return (
                            <div key={key} className="bg-white rounded-lg border border-amber-100 p-3 space-y-2">
                              <p className="text-xs text-slate-700">
                                {n && <b>בעיה {n}: </b>}
                                לבית הספר <b>{school.school_name}</b> מוגדרים <b>{q.advisor_ids.length} יועצים מלווים ל{q.part_label}</b>
                                {q.stage_scope && DIVISION_LABELS[q.stage_scope] && <> (בפגישת ה{DIVISION_LABELS[q.stage_scope]})</>}.
                                {" "}עבור מי לקבוע את הפגישה?
                              </p>
                              <div className="flex items-center gap-1.5 flex-wrap">
                                {q.advisor_ids.map(id => (
                                  <button key={id} type="button" disabled={saving} onClick={() => chooseAdvisors([{ school, q }], [id])}
                                    className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
                                    {advisorNames(q, [id]) || "יועץ"}
                                  </button>
                                ))}
                                <button type="button" disabled={saving} onClick={() => chooseAdvisors([{ school, q }], null)}
                                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 disabled:opacity-50">
                                  כלל היועצים המלווים — פגישה אחת עם כולם
                                </button>
                                {changingChoices.has(key) && (
                                  <button type="button" onClick={() => setChangingChoices(prev => { const next = new Set(prev); next.delete(key); return next; })}
                                    className="text-xs text-slate-500 hover:underline">
                                    ביטול
                                  </button>
                                )}
                              </div>
                              <p className="text-[11px] text-slate-500">בבחירת כלל היועצים, בית הספר יוכל לבחור רק מועדים שבהם כולם פנויים.</p>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}

              {saveError && <p role="alert" className="text-red-600 bg-red-50 rounded-lg px-3 py-2">{saveError}</p>}
            </>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100 flex-wrap">
          <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">
            {taskId ? "סגירה" : "ביטול"}
          </button>
          <div className="flex items-center gap-2">
            {!taskId && remainingSchools.length > 0 && (
              <button type="button" onClick={handleExport} className="text-sm px-4 py-2 rounded-xl font-medium bg-green-50 text-green-700 border border-green-200 hover:bg-green-100">
                ייצוא לאקסל
              </button>
            )}
            <div className="flex flex-col items-end gap-1">
              {taskId ? (
                retrySuccess ? (
                  <span className="text-xs text-emerald-700">המשימה הופעלה ונשלחה בהצלחה ✓</span>
                ) : !checking && result && remainingSchools.length > 0 ? (
                  <span className="text-xs text-slate-500">ברגע שכל הבעיות ייפתרו, המשימה תישלח אוטומטית</span>
                ) : null
              ) : (
                !checking && result && remainingSchools.length > 0 && (
                  <span className="text-xs text-slate-500">יש להשלים את כל הבעיות או להסיר את בתי הספר הבעייתיים כדי להמשיך</span>
                )
              )}
              <button
                type="button"
                onClick={() => taskId ? handleRetryNow() : onProceed(Array.from(removedSchoolIds), meetingOverrides)}
                disabled={taskId ? (checking || retrying || retrySuccess) : (checking || remainingSchools.length > 0)}
                className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {taskId ? (retrying ? "בודק..." : "בדוק ושלח עכשיו") : "צור משימה"}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
