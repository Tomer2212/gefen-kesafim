import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useBlocker } from "react-router-dom";
import axios from "axios";
import { useCallNoteWindows } from "../../context/CallNoteWindowsContext";
import { normalizeTimeValue, TimeInput } from "./TimeInput";
import { UserMultiSelect } from "./UserMultiSelect";
import { NotesPopover } from "./NotesPopover";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { counterpartLabels } from "../calls/CallRow";
import RowActionsMenu from "../RowActionsMenu";
import OfflineOverlapModal, { offlineOverlapOf } from "./OfflineOverlapModal";
import { OFFLINE_KIND_OPTIONS, offlineKindLabel } from "./offlineKinds";

function formatDuration(seconds) {
  if (!seconds) return "0:00";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

// call_time from the backend is a UTC ISO timestamp (Voicenter's raw format) — `new Date`
// parses the UTC offset correctly and `getHours`/`getMinutes` then localize to the browser's
// timezone (Israel), same conversion already used for calls elsewhere (e.g. CallRow.jsx).
// A naive `iso.slice(11, 16)` grabs the raw UTC digits instead, which is 2-3 hours off.
function formatCallTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function computeCallEndHM(iso, durationSeconds) {
  if (!iso) return "—";
  const start = new Date(iso);
  if (isNaN(start)) return "—";
  const end = new Date(start.getTime() + (durationSeconds || 0) * 1000);
  return `${String(end.getHours()).padStart(2, "0")}:${String(end.getMinutes()).padStart(2, "0")}`;
}

function hmToMinutes(hm) {
  const [h, m] = String(hm || "").split(":").map(Number);
  return Number.isNaN(h) || Number.isNaN(m) ? null : h * 60 + m;
}

function spanSeconds(start, end) {
  const s = hmToMinutes(start), e = hmToMinutes(end);
  return s == null || e == null ? 0 : Math.max(0, e - s) * 60;
}

// A span is valid only when both times are set and the end is after the start.
function spanProblems(start, end) {
  const out = [];
  const s = normalizeTimeValue(start), e = normalizeTimeValue(end);
  if (!s) out.push("שעת התחלה");
  if (!e) out.push("שעת סיום");
  if (s && e && hmToMinutes(e) <= hmToMinutes(s)) out.push("שעת סיום אחרי שעת ההתחלה");
  return out;
}

const SPLIT_HINT = "אפשר לרשום את כל זמן העבודה, גם אם היו באמצע שיחות — המערכת תוריד לבד את זמן השיחות כדי שלא ייספר פעמיים.";

function errorText(err) {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : "השמירה נכשלה — נסה שוב";
}

function DeleteOfflineBlockModal({ block, part, partsCount, deleting, onConfirm, onCancel }) {
  // A row of a span split into 2+ rows: delete only that row, or the whole report.
  const askScope = !!part && partsCount > 1;
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="delete-offline-block-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-5"
      >
        <div>
          <h2 id="delete-offline-block-title" className="font-bold text-slate-900 text-lg">מחיקת עדכון</h2>
          {askScope ? (
            <p className="text-sm text-slate-600 mt-1">
              הדיווח <span dir="ltr">{block.start_time}–{block.end_time}</span> פוצל ל-{partsCount} שורות סביב השיחות.
              למחוק רק את השורה <span dir="ltr">{part.start_time}–{part.end_time}</span>, או את כל השורות של הדיווח?
            </p>
          ) : (
            <p className="text-sm text-slate-600 mt-1">
              למחוק את כל הדיווח <span dir="ltr">{block.start_time}–{block.end_time}</span>
              {partsCount > 1 ? ` (${partsCount} חלקים)` : ""}?
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {askScope && (
            <button onClick={() => onConfirm("part")} disabled={deleting} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2 text-red-600">
              {deleting ? "מוחק..." : "מחק רק את השורה הזו"}
            </button>
          )}
          <button onClick={() => onConfirm("block")} disabled={deleting} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2 text-red-600">
            {deleting ? "מוחק..." : askScope ? "מחק את כל השורות" : "מחק"}
          </button>
          <button onClick={onCancel} disabled={deleting} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2">ביטול</button>
        </div>
      </div>
    </div>
  );
}

// Taking out a call that was attached by an answer to "is it related to the meeting?".
function DetachCallModal({ call, busy, onConfirm, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="detach-call-title"
        onKeyDown={handleKeyDown} dir="rtl" className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-5">
        <div>
          <h2 id="detach-call-title" className="font-bold text-slate-900 text-lg">להוציא את השיחה מהפגישה?</h2>
          <p className="text-sm text-slate-600 mt-1">
            השיחה של {call.advisor_name || "משתמש אחר"} עם {call.contact_name || "איש הקשר"} ב-<span dir="ltr">{formatCallTime(call.call_time)}</span> לא
            תיספר יותר בזמן הפגישה. אפשר לצרף אותה שוב מכאן בכל זמן.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button onClick={onCancel} disabled={busy} autoFocus className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2">ביטול</button>
          <button onClick={onConfirm} disabled={busy} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2 text-red-600">
            {busy ? "מוציא..." : "הוצא מהפגישה"}
          </button>
        </div>
      </div>
    </div>
  );
}

function EditScopeModal({ ask, onChoose, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const { block, part, partsCount } = ask;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="offline-edit-scope-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-5"
      >
        <div>
          <h2 id="offline-edit-scope-title" className="font-bold text-slate-900 text-lg">על מה להחיל את השינוי?</h2>
          <p className="text-sm text-slate-600 mt-1">
            הדיווח <span dir="ltr">{block.start_time}–{block.end_time}</span> פוצל ל-{partsCount} שורות סביב השיחות.
          </p>
        </div>
        <div className="flex flex-col gap-2">
          <button onClick={() => onChoose("part")} className="btn-blue text-sm px-4 py-2">
            רק השורה הזו (<span dir="ltr">{part.start_time}–{part.end_time}</span>)
          </button>
          <button onClick={() => onChoose("block")} className="btn-ghost text-sm px-4 py-2">כל השורות של הדיווח</button>
          <button onClick={onCancel} className="btn-ghost text-sm px-4 py-2">ביטול</button>
        </div>
      </div>
    </div>
  );
}

function UnsavedOfflineWorkModal({ missing, saving, onSave, onDiscard, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="unsaved-offline-modal-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-lg flex flex-col gap-5"
      >
        <div>
          <h2 id="unsaved-offline-modal-title" className="font-bold text-slate-900 text-lg">נא לשים לב!</h2>
          <p className="text-sm text-slate-500 mt-1">
            העדכון שהתחלת להוסיף טרם נשמר, מה ברצונך לעשות?
          </p>
          {missing.length > 0 && (
            <p className="text-xs text-red-600 mt-2" role="alert">
              יש להשלים לפני שמירה: {missing.join(", ")}
            </p>
          )}
        </div>
        <div className="flex gap-2">
          <button
            onClick={onSave}
            disabled={saving || missing.length > 0}
            className="btn-green-light flex-1 whitespace-nowrap text-sm px-4 py-2"
          >
            {saving ? "שומר..." : "שמור שינויים"}
          </button>
          <button onClick={onCancel} disabled={saving} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2">ביטול</button>
          <button onClick={onDiscard} disabled={saving} className="btn-ghost flex-1 whitespace-nowrap text-sm px-4 py-2">אל תשמור</button>
        </div>
      </div>
    </div>
  );
}

export function MeetingActualDetail({ meeting, onMeetingPatched }) {
  const { openCallNote } = useCallNoteWindows();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState(null);
  const [usersWithAccess, setUsersWithAccess] = useState([]);
  const [currentUser, setCurrentUser] = useState(null);
  const [addingOffline, setAddingOffline] = useState(false);
  const [draft, setDraft] = useState({ kind: "", start_time: "", end_time: "", notes: "" });
  const [savingDraft, setSavingDraft] = useState(false);
  const [draftError, setDraftError] = useState("");
  // Editing the whole reported span of a split entry (✏️).
  const [editingBlock, setEditingBlock] = useState(null);
  const [savingBlock, setSavingBlock] = useState(false);
  const [blockError, setBlockError] = useState("");
  const [deletingBlock, setDeletingBlock] = useState(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  // "רק השורה הזו או כל השורות?" before editing one row of a split span: {block, part, partsCount, run(scope)}.
  const [scopeAsk, setScopeAsk] = useState(null);
  // "הזמן הזה כבר דווח" — the server refused hours that overlap the user's other offline work.
  const [overlap, setOverlap] = useState(null);
  // meeting_call_questions: a call to take out again / an answer being saved.
  const [detachingCall, setDetachingCall] = useState(null);
  const [questionBusy, setQuestionBusy] = useState(null);
  const [questionError, setQuestionError] = useState("");
  const [reassignOpenFor, setReassignOpenFor] = useState(null);
  const reassignAnchorRef = useRef(null);
  const closeReassignMenu = useCallback(() => setReassignOpenFor(null), []);

  async function load() {
    setLoading(true);
    setError("");
    try {
      const res = await axios.get(`/schools/${meeting.school_id}/meetings/${meeting.id}/actual-detail`);
      setDetail(res.data);
      // Opening the row re-syncs calls server-side — push the result into the row's own
      // "בפועל" columns and status right away instead of waiting for the next poll.
      if (res.data.meeting_patch) onMeetingPatched?.(meeting.id, res.data.meeting_patch);
    } catch {
      setError("שגיאה בטעינת פירוט הפעילות — נסה לרענן");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    axios.get(`/schools/${meeting.school_id}/users-with-access`)
      .then(res => setUsersWithAccess(res.data || []))
      .catch(() => { /* non-fatal */ });
    axios.get("/schools/users/me")
      .then(res => setCurrentUser(res.data || null))
      .catch(() => { /* non-fatal */ });
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [meeting.id]);

  const draftMissing = draft.kind ? [] : ["סוג"];
  draftMissing.push(...spanProblems(draft.start_time, draft.end_time));
  if (draft.notes.trim().length < 10) draftMissing.push("הערות (לפחות 10 תווים)");

  const draftDirty = addingOffline && (draft.kind || draft.start_time || draft.end_time || draft.notes);
  const blocker = useBlocker(!!draftDirty);

  function resetDraft() {
    setAddingOffline(false);
    setDraft({ kind: "", start_time: "", end_time: "", notes: "" });
    setDraftError("");
  }

  async function saveDraft() {
    if (draftMissing.length > 0) return false;
    setSavingDraft(true);
    try {
      await axios.post(`/schools/${meeting.school_id}/meetings/${meeting.id}/offline-work`, {
        start_time: normalizeTimeValue(draft.start_time),
        end_time: normalizeTimeValue(draft.end_time),
        notes: draft.notes.trim(),
        kind: draft.kind,
      });
      resetDraft();
      load();
      return true;
    } catch (err) {
      const hit = offlineOverlapOf(err);
      if (hit) setOverlap(hit);
      setDraftError(hit ? "" : errorText(err));
      return false;
    } finally {
      setSavingDraft(false);
    }
  }

  async function saveBlockEdit() {
    if (!editingBlock || spanProblems(editingBlock.start_time, editingBlock.end_time).length > 0) return;
    setSavingBlock(true);
    setBlockError("");
    try {
      await axios.patch(`/schools/${meeting.school_id}/meetings/${meeting.id}/offline-work/${editingBlock.id}`, {
        start_time: normalizeTimeValue(editingBlock.start_time),
        end_time: normalizeTimeValue(editingBlock.end_time),
        scope: editingBlock.scope || "block",
      });
      setEditingBlock(null);
      load();
    } catch (err) {
      const hit = offlineOverlapOf(err);
      if (hit) setOverlap(hit);
      setBlockError(hit ? "" : errorText(err));
    } finally {
      setSavingBlock(false);
    }
  }

  async function confirmDeleteBlock(scope) {
    if (!deletingBlock) return;
    setDeleteBusy(true);
    await deleteOffline(scope === "part" ? deletingBlock.part.id : deletingBlock.block.id, scope);
    setDeleteBusy(false);
    setDeletingBlock(null);
  }

  async function saveCallNote(callId, notes) {
    try { await axios.patch(`/schools/meetings/${meeting.id}/call-links/${callId}/notes`, { notes }); } catch { /* non-fatal */ }
    load();
  }

  async function patchOffline(entryId, patch) {
    try {
      await axios.patch(`/schools/${meeting.school_id}/meetings/${meeting.id}/offline-work/${entryId}`, patch);
    } catch (err) {
      const hit = offlineOverlapOf(err);
      if (hit) setOverlap(hit);
    }
    load();
  }

  async function deleteOffline(entryId, scope = "block") {
    try { await axios.delete(`/schools/${meeting.school_id}/meetings/${meeting.id}/offline-work/${entryId}`, { params: { scope } }); } catch { /* non-fatal */ }
    await load();
  }

  // "is it related to the meeting?" — answered from the panel ("צרף לפגישה" / "לא קשורה" / take out).
  async function answerQuestion(questionId, meetingId) {
    setQuestionBusy(questionId);
    setQuestionError("");
    try {
      await axios.post(`/schools/meetings/call-questions/${questionId}/answer`, { meeting_id: meetingId });
      setDetachingCall(null);
      await load();
    } catch (err) {
      setQuestionError(errorText(err));
    } finally {
      setQuestionBusy(null);
    }
  }

  async function reassignCall(callId, targetMeetingId) {
    try { await axios.patch(`/schools/meetings/${meeting.id}/call-links/${callId}/reassign`, { target_meeting_id: targetMeetingId }); } catch { /* non-fatal */ }
    setReassignOpenFor(null);
    load();
  }

  if (loading) {
    return (
      <div className="py-6 flex justify-center" role="status" aria-label="טוען פירוט פעילות">
        <div aria-hidden="true" className="spinner w-6 h-6" />
      </div>
    );
  }
  if (error) {
    return (
      <div className="py-4 text-center" role="alert">
        <p className="text-red-600 text-sm mb-2">{error}</p>
        <button onClick={load} className="btn-blue text-xs px-3 py-1.5">רענן</button>
      </div>
    );
  }

  const calls = detail?.calls || [];
  const offlineEntries = detail?.offline_entries || [];
  const otherMeetings = detail?.other_meetings_same_day || [];
  const otherUsersCalls = detail?.other_users_calls || [];
  // An entry with block_id is a part of a span reported once and split around the calls
  // (backend offline_work_split); a span fully covered by calls has no part and gets its own row.
  const blocks = detail?.offline_blocks || [];
  const blocksById = Object.fromEntries(blocks.map(b => [b.id, b]));
  const partsCount = {};
  for (const e of offlineEntries) if (e.block_id) partsCount[e.block_id] = (partsCount[e.block_id] || 0) + 1;
  const timeline = [
    ...calls.map(c => ({ kind: "call", start: formatCallTime(c.call_time), key: `c-${c.call_id}`, c })),
    // `span` = what ✏️/🗑️ edit: the reported block, or a legacy entry (no block) itself — its two
    // times are always sent together, so a move is never rejected half-way (end before start).
    ...offlineEntries.map(e => ({ kind: "offline", start: e.start_time || "", key: `o-${e.id}`, e, block: blocksById[e.block_id], span: blocksById[e.block_id] || e })),
    ...blocks.filter(b => !partsCount[b.id]).map(b => ({ kind: "covered", start: b.start_time || "", key: `b-${b.id}`, block: b, span: b })),
  ].sort((a, b) => a.start.localeCompare(b.start));
  // The edit row of a span goes right after its last row.
  const lastRowOfSpan = {};
  timeline.forEach((item, i) => { if (item.span) lastRowOfSpan[item.span.id] = i; });

  function renderCallRow(c) {
    return (
      <tr className="border-b border-slate-300 last:border-0">
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">
          שיחה
          {c.question_id && <span className="block text-[11px] text-slate-400 leading-tight">צורפה לפי תשובה</span>}
        </td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">{c.advisor_name || "—"}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">{counterpartLabels(c, c.counterpart_phone).role || "—"}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">{counterpartLabels(c, c.counterpart_phone).name || "—"}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">{formatCallTime(c.call_time)}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">{computeCallEndHM(c.call_time, c.duration_seconds)}</td>
        <td className="py-1.5 pl-2">
          <NotesPopover
            value={c.notes}
            canEdit={!!currentUser && (!c.advisor_id || c.advisor_id === currentUser.id)}
            onSave={v => saveCallNote(c.call_id, v)}
            ariaLabel="הערה לשיחה"
          />
        </td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">
          {formatDuration(c.duration_seconds)}
          {c.counted_seconds != null && c.counted_seconds < (c.duration_seconds || 0) && (
            <span className="text-amber-600 text-xs" dir="rtl" title="שיחה זו חופפת לשיחה אחרת של אותו משתמש, ולכן הזמן החופף נספר פעם אחת"> (נספרו {formatDuration(c.counted_seconds)})</span>
          )}
        </td>
        <td className="py-1.5 pl-2 text-center">
          {c.ai_summary ? (
            <button type="button"
              onClick={() => openCallNote({ windowLabel: "סיכום שיחה", title: c.contact_name || "שיחה", kind: "summary", text: c.ai_summary })}
              className="text-slate-400 hover:text-blue-600 transition-colors" aria-label="הצג סיכום שיחה">📝</button>
          ) : <span className="text-slate-300 text-xs">—</span>}
        </td>
        <td className="py-1.5 text-center">
          <div className="flex items-center justify-center gap-2">
            {c.ai_transcript_available ? (
              <button type="button"
                onClick={() => openCallNote({ windowLabel: "תמלול שיחה", title: c.contact_name || "שיחה", kind: "transcript", callId: c.call_id, callTime: c.call_time })}
                className="text-slate-400 hover:text-blue-600 transition-colors" aria-label="הצג תמלול שיחה">📝</button>
            ) : <span className="text-slate-300 text-xs">—</span>}
            {otherMeetings.length > 0 && (
              <div>
                <button type="button" ref={reassignOpenFor === c.call_id ? reassignAnchorRef : undefined}
                  onClick={() => setReassignOpenFor(reassignOpenFor === c.call_id ? null : c.call_id)}
                  aria-haspopup="menu" aria-expanded={reassignOpenFor === c.call_id}
                  className="text-slate-400 hover:text-slate-700 text-xs" aria-label="העבר שיחה לפגישה אחרת" title="העבר לפגישה אחרת">↔</button>
                {reassignOpenFor === c.call_id && (
                  <RowActionsMenu anchorRef={reassignAnchorRef} onClose={closeReassignMenu} className="min-w-[170px]">
                    {otherMeetings.map(om => (
                      <button key={om.id} type="button" onClick={() => reassignCall(c.call_id, om.id)}
                        className="w-full text-right px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 whitespace-nowrap">
                        העבר לפגישה {om.start_time || "—"}-{om.end_time || "—"}
                      </button>
                    ))}
                  </RowActionsMenu>
                )}
              </div>
            )}
          </div>
        </td>
        <td className="py-1.5 text-center">
          {c.question_id && (detail?.can_detach_answered_calls || c.advisor_id === currentUser?.id) ? (
            <button type="button" onClick={() => setDetachingCall(c)}
              aria-label="הוצא את השיחה מהפגישה" title="הוצא את השיחה מהפגישה"
              className="text-slate-400 hover:text-red-600 transition-colors text-xs">✕</button>
          ) : <span className="text-slate-300 text-xs">—</span>}
        </td>
      </tr>
    );
  }

  // A row of a span split into 2+ rows asks first; anything else goes straight to the whole span.
  function withScope(e, run) {
    const block = e.block_id ? blocksById[e.block_id] : null;
    if (block && (partsCount[block.id] || 0) > 1) setScopeAsk({ block, part: e, partsCount: partsCount[block.id], run });
    else run("block");
  }

  function offlineUsersCell(e) {
    return (
      <UserMultiSelect
        options={usersWithAccess.map(u => ({ key: u.id, name: u.full_name }))}
        selected={(e.users || []).map(u => ({ key: u.id, name: u.full_name }))}
        onChange={sel => withScope(e, scope => patchOffline(e.id, { user_ids: sel.map(s => s.key), scope }))}
      />
    );
  }

  function offlineNotesCell(e) {
    return (
      <NotesPopover
        value={e.notes}
        canEdit={!!currentUser && (!e.created_by || e.created_by === currentUser.id)}
        onSave={v => withScope(e, scope => patchOffline(e.id, { notes: v, scope }))}
        ariaLabel="הערה לעדכון"
      />
    );
  }

  // `part` = the row clicked when it is one row of a split span (asked "only this row or all?").
  function blockActions(block, part = null) {
    function startEdit() {
      setBlockError("");
      const editSpan = () => setEditingBlock({ id: block.id, start_time: block.start_time, end_time: block.end_time });
      if (!part) return editSpan();
      withScope(part, scope => (scope === "part"
        ? setEditingBlock({ id: part.id, start_time: part.start_time, end_time: part.end_time, scope: "part" })
        : editSpan()));
    }
    return (
      <div className="flex items-center justify-center gap-2">
        <button type="button"
          onClick={startEdit}
          aria-label="ערוך את שעות הדיווח" title="ערוך את שעות הדיווח"
          className="text-slate-400 hover:text-blue-600 transition-colors">✏️</button>
        <button type="button" onClick={() => setDeletingBlock({ block, part, partsCount: partsCount[block.id] || 0 })}
          aria-label="מחק את העדכון" className="text-slate-400 hover:text-red-600 transition-colors">🗑️</button>
      </div>
    );
  }

  // Which span a part was split from, under the row type.
  function blockTag(block) {
    return (
      <span className="block text-[11px] text-slate-400 leading-tight" title="זמן השיחות הורד מהדיווח כדי שלא ייספר פעמיים">
        מתוך דיווח <span dir="ltr">{block.start_time}–{block.end_time}</span>
      </span>
    );
  }

  function renderOfflineRow(e, block, span) {
    // A part's times come from the split; hours are edited through ✏️ (the whole span).
    return (
      <tr className="border-b border-slate-300 last:border-0">
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">
          {offlineKindLabel(e.kind)}{block && (block.start_time !== e.start_time || block.end_time !== e.end_time) && blockTag(block)}
        </td>
        <td className="py-1.5 pl-2">{offlineUsersCell(e)}</td>
        <td className="py-1.5 pl-2 text-slate-300">—</td>
        <td className="py-1.5 pl-2 text-slate-300">—</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">{e.start_time}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">{e.end_time}</td>
        <td className="py-1.5 pl-2">{offlineNotesCell(e)}</td>
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">{formatDuration(spanSeconds(e.start_time, e.end_time))}</td>
        <td className="py-1.5 pl-2 text-center text-slate-300 text-xs">—</td>
        <td className="py-1.5 text-center text-slate-300 text-xs">—</td>
        <td className="py-1.5 text-center">{blockActions(span, block ? e : null)}</td>
      </tr>
    );
  }

  function renderCoveredRow(block) {
    return (
      <tr className="border-b border-slate-300 last:border-0 bg-slate-50/60">
        <td className="py-1.5 pl-2 text-slate-500 whitespace-nowrap">{offlineKindLabel(block.kind)}{blockTag(block)}</td>
        <td className="py-1.5 pl-2">{offlineUsersCell(block)}</td>
        <td colSpan={4} className="py-1.5 pl-2 text-slate-500 text-xs">כל הזמן של הדיווח חופף לשיחות, ולכן הוא כבר נספר בזמן השיחות</td>
        <td className="py-1.5 pl-2">{offlineNotesCell(block)}</td>
        <td className="py-1.5 pl-2 text-slate-500 whitespace-nowrap" dir="ltr">0:00</td>
        <td className="py-1.5 pl-2 text-center text-slate-300 text-xs">—</td>
        <td className="py-1.5 text-center text-slate-300 text-xs">—</td>
        <td className="py-1.5 text-center">{blockActions(block)}</td>
      </tr>
    );
  }

  function renderBlockEditRow() {
    const problems = spanProblems(editingBlock.start_time, editingBlock.end_time);
    return (
      <tr className="border-b border-slate-300 bg-blue-50/50">
        <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">{editingBlock.scope === "part" ? "שעות השורה" : "שעות הדיווח"}</td>
        <td colSpan={3} className="py-1.5 pl-2 text-[11px] text-slate-500">{SPLIT_HINT}</td>
        <td className="py-1.5 pl-2">
          <TimeInput value={editingBlock.start_time} ariaLabel="שעת התחלה של הדיווח"
            onChange={v => setEditingBlock(p => ({ ...p, start_time: v }))}
            hasError={problems.includes("שעת התחלה")} errorMessage="שדה חובה" />
        </td>
        <td className="py-1.5 pl-2">
          <TimeInput value={editingBlock.end_time} ariaLabel="שעת סיום של הדיווח"
            onChange={v => setEditingBlock(p => ({ ...p, end_time: v }))}
            hasError={problems.some(p => p !== "שעת התחלה")} errorMessage="שעת הסיום חייבת להיות אחרי שעת ההתחלה" />
        </td>
        <td colSpan={5} className="py-1.5 pl-2">
          <div className="flex flex-col items-start gap-1">
            {(problems.length > 0 || blockError) && (
              <p className="text-red-600 text-[11px] leading-tight" role="alert">
                {blockError || `יש למלא: ${problems.join(", ")}`}
              </p>
            )}
            <div className="flex items-center gap-2">
              <button type="button" onClick={saveBlockEdit} disabled={savingBlock || problems.length > 0}
                className="btn-blue text-xs px-3 py-1.5">{savingBlock ? "שומר..." : "שמור"}</button>
              <button type="button" onClick={() => setEditingBlock(null)} disabled={savingBlock}
                className="btn-ghost text-xs px-3 py-1.5">ביטול</button>
            </div>
          </div>
        </td>
      </tr>
    );
  }

  return (
    <div className="py-4 pr-6" dir="rtl" style={{ maxWidth: "55%" }}>
      <table className="w-full text-sm border-collapse">
        <thead>
          <tr className="text-xs text-slate-400 border-b border-slate-200">
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">סוג</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">משתמש</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">תפקיד צד שני</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">שם צד שני</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">שעת התחלה</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">שעת סיום</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">הערות</th>
            <th scope="col" className="text-right font-medium pb-1.5 pl-2">סה"כ</th>
            <th scope="col" className="text-center font-medium pb-1.5 pl-2">סיכום AI</th>
            <th scope="col" className="text-center font-medium pb-1.5">תמלול</th>
            <th scope="col" className="text-center font-medium pb-1.5"><span className="sr-only">פעולות</span></th>
          </tr>
        </thead>
        <tbody>
          {timeline.length === 0 && (
            <tr><td colSpan={11} className="text-center text-slate-400 text-xs py-3">אין פעילות רשומה עבור פגישה זו</td></tr>
          )}
          {timeline.map((item, i) => (
            <Fragment key={item.key}>
              {item.kind === "call" && renderCallRow(item.c)}
              {item.kind === "offline" && renderOfflineRow(item.e, item.block, item.span)}
              {item.kind === "covered" && renderCoveredRow(item.block)}
              {editingBlock && (editingBlock.scope === "part"
                ? item.e?.id === editingBlock.id
                : item.span && editingBlock.id === item.span.id && lastRowOfSpan[item.span.id] === i) && renderBlockEditRow()}
            </Fragment>
          ))}
          {addingOffline && (
            <tr className="bg-slate-50/60">
              <td colSpan={11} className="pt-1.5 pl-2 text-[11px] text-slate-500">{SPLIT_HINT}</td>
            </tr>
          )}
          {addingOffline && (
            <tr className="border-b border-slate-300 last:border-0 bg-slate-50/60">
              <td className="py-1.5 pl-2">
                <label className="sr-only" htmlFor="new-offline-kind">סוג (חובה)</label>
                <select
                  id="new-offline-kind"
                  value={draft.kind}
                  onChange={e => setDraft(p => ({ ...p, kind: e.target.value }))}
                  aria-required="true"
                  aria-invalid={!draft.kind}
                  className={`text-xs rounded-lg px-1.5 py-1 outline-none bg-white text-slate-700 ${
                    !draft.kind ? "border border-red-500 ring-1 ring-red-500" : "border border-slate-200 focus:border-blue-400"
                  }`}
                >
                  <option value="" disabled hidden></option>
                  {OFFLINE_KIND_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </td>
              <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap">{currentUser?.full_name || "—"}</td>
              <td className="py-1.5 pl-2 text-slate-300">—</td>
              <td className="py-1.5 pl-2 text-slate-300">—</td>
              <td className="py-1.5 pl-2">
                <TimeInput
                  value={draft.start_time}
                  onChange={v => setDraft(p => ({ ...p, start_time: v }))}
                  ariaLabel="שעת התחלה (חובה)"
                  hasError={!normalizeTimeValue(draft.start_time)}
                  errorMessage="שדה חובה"
                />
              </td>
              <td className="py-1.5 pl-2">
                <TimeInput
                  value={draft.end_time}
                  onChange={v => setDraft(p => ({ ...p, end_time: v }))}
                  ariaLabel="שעת סיום (חובה)"
                  hasError={!normalizeTimeValue(draft.end_time)}
                  errorMessage="שדה חובה"
                />
              </td>
              <td className="py-1.5 pl-2">
                <label className="sr-only" htmlFor="new-offline-notes">הערות (חובה, לפחות 10 תווים)</label>
                <textarea
                  id="new-offline-notes"
                  rows={1}
                  value={draft.notes}
                  onChange={e => setDraft(p => ({ ...p, notes: e.target.value }))}
                  placeholder="מה בוצע? (לפחות 10 תווים)"
                  aria-required="true"
                  aria-invalid={draft.notes.trim().length < 10}
                  className={`w-40 text-xs rounded-lg px-2 py-1 outline-none bg-white resize-y align-top ${
                    draft.notes.trim().length < 10 ? "border border-red-500 ring-1 ring-red-500 text-red-700" : "border border-slate-200 focus:border-blue-400"
                  }`}
                />
              </td>
              <td className="py-1.5 pl-2 text-slate-600 whitespace-nowrap" dir="ltr">
                {spanProblems(draft.start_time, draft.end_time).length > 0
                  ? "—"
                  : formatDuration(spanSeconds(normalizeTimeValue(draft.start_time), normalizeTimeValue(draft.end_time)))
                }
              </td>
              <td className="py-1.5 pl-2 text-center text-slate-300 text-xs">—</td>
              <td className="py-1.5 text-center text-slate-300 text-xs">—</td>
              <td className="py-1.5 pl-2">
                <div className="flex flex-col items-start gap-1">
                  {draftMissing.length > 0 && (
                    <p className="text-red-600 text-[11px] leading-tight" role="alert">
                      יש למלא: {draftMissing.join(", ")}
                    </p>
                  )}
                  {draftError && <p className="text-red-600 text-[11px] leading-tight" role="alert">{draftError}</p>}
                  <div className="flex items-center gap-2">
                    <button type="button" onClick={saveDraft} disabled={savingDraft || draftMissing.length > 0}
                      className="btn-blue text-xs px-3 py-1.5">
                      {savingDraft ? "שומר..." : "שמור"}
                    </button>
                    <button type="button" onClick={resetDraft} disabled={savingDraft}
                      className="btn-ghost text-xs px-3 py-1.5">ביטול</button>
                  </div>
                </div>
              </td>
            </tr>
          )}
        </tbody>
      </table>

      {!addingOffline && (
        <div className="mt-3">
          <button type="button" onClick={() => setAddingOffline(true)}
            className="text-xs font-medium text-blue-700 hover:text-blue-900 hover:underline">
            + הוסף עדכון
          </button>
        </div>
      )}

      {otherUsersCalls.length > 0 && (
        <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50/70 p-3">
          <h4 className="text-xs font-bold text-slate-600">שיחות של משתמשים אחרים מאותו יום — לא נספרות בפגישה</h4>
          <p className="text-[11px] text-slate-500 mb-2">
            מי שביצע את השיחות האלה לא מבצע את הפגישה, ולכן שיחה נכנסת לפגישה רק אחרי שאומרים שהיא קשורה אליה.
          </p>
          {questionError && <p role="alert" className="text-xs text-red-600 mb-1">{questionError}</p>}
          <ul className="flex flex-col gap-1.5">
            {otherUsersCalls.map(q => (
              <li key={q.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-600">
                <span className="font-medium text-slate-700">{(q.asked_names || []).join(", ") || "משתמש אחר"}</span>
                <span>{q.contact_name || "איש קשר"}{q.contact_role ? ` (${q.contact_role})` : ""}</span>
                <span dir="ltr">{formatCallTime(q.call_time)}–{computeCallEndHM(q.call_time, q.duration_seconds)}</span>
                <span dir="ltr">{formatDuration(q.duration_seconds)}</span>
                <span className={q.status === "pending" ? "text-amber-600" : "text-slate-400"}>
                  {q.status === "pending" ? "ממתינה לתשובה" : `סומנה: לא קשורה${q.answered_by_name ? ` (${q.answered_by_name})` : ""}${q.applies_to_day ? " — תשובה לכל היום" : ""}`}
                </span>
                {q.can_answer && (
                  <span className="flex items-center gap-2">
                    <button type="button" disabled={questionBusy !== null} onClick={() => answerQuestion(q.id, meeting.id)}
                      className="text-blue-700 hover:text-blue-900 hover:underline font-medium disabled:opacity-50">
                      {questionBusy === q.id ? "שומר..." : "צרף לפגישה"}
                    </button>
                    {q.status === "pending" && (
                      <button type="button" disabled={questionBusy !== null} onClick={() => answerQuestion(q.id, null)}
                        className="text-slate-500 hover:text-slate-800 hover:underline disabled:opacity-50">לא קשורה</button>
                    )}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {detachingCall && (
        <DetachCallModal
          call={detachingCall}
          busy={questionBusy !== null}
          onConfirm={() => answerQuestion(detachingCall.question_id, null)}
          onCancel={() => setDetachingCall(null)}
        />
      )}

      {deletingBlock && (
        <DeleteOfflineBlockModal
          block={deletingBlock.block}
          part={deletingBlock.part}
          partsCount={deletingBlock.partsCount}
          deleting={deleteBusy}
          onConfirm={confirmDeleteBlock}
          onCancel={() => setDeletingBlock(null)}
        />
      )}

      {scopeAsk && (
        <EditScopeModal
          ask={scopeAsk}
          onChoose={scope => { const run = scopeAsk.run; setScopeAsk(null); run(scope); }}
          onCancel={() => setScopeAsk(null)}
        />
      )}

      {overlap && <OfflineOverlapModal overlap={overlap} onClose={() => setOverlap(null)} />}
      {blocker.state === "blocked" && (
        <UnsavedOfflineWorkModal
          missing={draftMissing}
          saving={savingDraft}
          onSave={async () => {
            const ok = await saveDraft();
            if (ok) blocker.proceed();
          }}
          onDiscard={() => {
            resetDraft();
            blocker.proceed();
          }}
          onCancel={() => blocker.reset()}
        />
      )}
    </div>
  );
}
