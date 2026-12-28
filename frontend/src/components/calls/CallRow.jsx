import { memo, useCallback, useId, useRef, useState } from "react";
import axios from "axios";
import { Link } from "react-router-dom";
import { useCallNoteWindows } from "../../context/CallNoteWindowsContext";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { SchoolPickerModal } from "../meetings/SchoolPickerCell";
import RowActionsMenu from "../RowActionsMenu";
import LinkedMeetingTooltip from "./LinkedMeetingTooltip";

export const STATUS_LABELS = {
  ANSWER: { label: "נענתה", dot: "#22c55e" },
  NOANSWER: { label: "לא נענתה", dot: "#94a3b8" },
  BUSY: { label: "תפוס", dot: "#eab308" },
  ABANDONE: { label: "ננטשה", dot: "#ef4444" },
  CANCEL: { label: "אין מענה", dot: "#94a3b8" },
};
export const DEFAULT_STATUS = { label: "לא ידוע", dot: "#94a3b8" };

function ArrowIcon({ pointing, color }) {
  const d = pointing === "left" ? "M20 12H4m6-6l-6 6 6 6" : "M4 12h16m-6-6l6 6-6 6";
  return (
    <svg aria-hidden="true" className="w-3.5 h-3.5 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2.5}>
      <path strokeLinecap="round" strokeLinejoin="round" d={d} />
    </svg>
  );
}

export function formatDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  const pad = n => String(n).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${String(d.getFullYear()).slice(-2)}`;
}
export function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  const pad = n => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export function formatDuration(seconds) {
  if (!seconds) return "0:00";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}
function localDigits(raw) {
  let digits = String(raw || "").replace(/\D/g, "");
  if (digits.startsWith("972")) digits = "0" + digits.slice(3);
  return digits;
}

// Israeli landline: 9 local digits with a one-digit area code (02/03/04/08/09).
export function isLandline(raw) {
  return /^0[2-489]\d{7}$/.test(localDigits(raw));
}

// Israeli numbers arrive with a "972" international prefix — display them the way
// they're dialed locally instead: "0XX-XXXXXXX" for mobiles, "0X-XXXXXXX" for landlines.
// Any other country code is shown as-is.
export function formatPhone(raw) {
  if (!raw) return "—";
  const digits = localDigits(raw);
  if (digits.length <= 3) return digits;
  const cut = isLandline(digits) ? 2 : 3;
  return `${digits.slice(0, cut)}-${digits.slice(cut)}`;
}

// The school's own main line (backend role "טלפון בית הספר") isn't a person — for a
// landline, show that label as the counterpart's name and leave the role empty, instead
// of repeating the school name (already in its own column). Named contacts are unchanged.
const SCHOOL_PHONE_ROLE = "טלפון בית הספר";
export function counterpartLabels(call, phone) {
  if (call.contact_role === SCHOOL_PHONE_ROLE && isLandline(phone)) {
    return { name: SCHOOL_PHONE_ROLE, role: null };
  }
  return { name: call.contact_name, role: call.contact_role };
}

export function computeEndTimeIso(startIso, durationSeconds) {
  if (!startIso) return null;
  const d = new Date(startIso);
  if (isNaN(d)) return null;
  return new Date(d.getTime() + (durationSeconds || 0) * 1000).toISOString();
}

// The cards a call belongs to: the school its contact matched, then the cards it was linked
// to by hand (schools / districts / ownerships), without repeats. Shown in "שם מוסד".
export function callSchoolCards(call, extra = []) {
  const cards = [];
  if (call.school_id && call.school_name) cards.push({ id: call.school_id, name: call.school_name, client_type: "school" });
  for (const c of [...(call.linked_schools || []), ...extra]) {
    if (c?.id && c.name && !cards.some(x => x.id === c.id)) cards.push(c);
  }
  return cards;
}

// A link to one of an ambiguous call's candidates answers its "ממתין לשיוך" question
// (the server closes it too — calls_router._close_prompt_answered_by_link).
export function linkAnswersPending(call, cardId) {
  return !!call.pending_school_resolution && (call.candidate_schools || []).some(s => s.id === cardId);
}

// The call after "הסר שיוך שיחה" took cardId off it: an ambiguous question the link had answered
// shows "ממתין לשיוך" again (with its candidates, so a new link answers it); an unknown number's
// shows nothing — its popup asks again. `reopened` = the unlink-school response.
export function unlinkedCallPatch(call, cardId, reopened) {
  const patch = { linked_schools: (call.linked_schools || []).filter(x => x.id !== cardId) };
  if (reopened?.pending_school_resolution) {
    patch.pending_school_resolution = true;
    patch.candidate_schools = reopened.candidate_schools || [];
  }
  return { ...call, ...patch };
}

// A line assigned to an office phone (ניהול → הגדרות) is named after it: "{label} – {org name}".
export function callAdvisorLabel(call) {
  return call.advisor_profile?.full_name || call.advisor_profile?.email || call.org_phone_label || call.representative_name || "—";
}

function cardPath(card) {
  return card.client_type === "district" || card.client_type === "ownership"
    ? `/client/${card.id}` : `/school/${card.id}?tab=meetings`;
}

function buildWindowTitle(call, advisorLabel) {
  const parts = [formatDate(call.start_time), advisorLabel];
  const { name } = counterpartLabels(call, call.counterpart_phone);
  if (name) parts.push(name);
  parts.push(formatPhone(call.counterpart_phone));
  return parts.join(" - ");
}

// "שיוך לפגישה" (personal area + ניהול → שיחות): "כן" opens the meeting the call counts in on hover / focus.
function LinkedMeetingCell({ meeting }) {
  const anchorRef = useRef(null);
  const [open, setOpen] = useState(false);
  const tooltipId = useId();
  if (!meeting) return <td className="py-2.5 px-2 text-sm text-slate-400 whitespace-nowrap">לא</td>;
  return (
    <td className="py-2.5 px-2 text-sm whitespace-nowrap">
      <button ref={anchorRef} type="button"
        onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onKeyDown={e => { if (e.key === "Escape") setOpen(false); }}
        aria-describedby={open ? tooltipId : undefined}
        className="text-blue-700 font-medium underline decoration-dotted underline-offset-2 hover:text-blue-900 cursor-default">
        כן
      </button>
      {open && <LinkedMeetingTooltip meeting={meeting} anchorRef={anchorRef} id={tooltipId} />}
    </td>
  );
}

function AlreadyCountedModal({ note, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }} dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="already-counted-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-4">
        <h2 id="already-counted-title" className="font-bold text-slate-900">השיחה שויכה</h2>
        <p className="text-sm text-slate-600 leading-relaxed">
          השיחה שויכה גם אצלך ל{note.card}. היא כבר נספרה שם דרך {note.via}, ולכן לא תיספר פעם נוספת במשך השיחות ובפגישה.
        </p>
        <button type="button" onClick={onClose} className="btn-blue text-sm px-4 py-2 self-end">הבנתי</button>
      </div>
    </div>
  );
}

// "לבית הספר X" / "למחוז דרום" (a district's name already says "מחוז") / "לבעלות X".
function toCardPhrase(card) {
  if (card.client_type === "district") return `ל${card.name}`;
  return `${card.client_type === "ownership" ? "לבעלות" : "לבית הספר"} ${card.name}`;
}

// "הסר שיוך שיחה" — undoes a manual link (calls_router.unlink_call_school). The server decides who
// may (call.unlink_call_ids in a card's tab, linked_schools[].can_unlink in the personal area).
function UnlinkCallModal({ call, card, schoolTab, onClose, onUnlinked }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const ids = schoolTab ? call.unlink_call_ids : [call.call_id];
      const res = await axios.post(`/calls/calls/${ids[0]}/unlink-school`, {
        school_id: card.id, mirror_call_ids: ids.slice(1), call_time: call.start_time,
      });
      onUnlinked(res.data || {});
    } catch (e) {
      const detail = e.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "הסרת השיוך נכשלה — נסו שוב");
      setBusy(false);
    }
  }
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }} dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="unlink-call-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-4">
        <h2 id="unlink-call-title" className="font-bold text-slate-900">הסרת שיוך שיחה</h2>
        <p className="text-sm text-slate-700 leading-relaxed">
          האם אתה בטוח שאתה מעוניין לבטל את שיוך השיחה {toCardPhrase(card)}?
        </p>
        <p className="text-xs text-slate-500 leading-relaxed">
          השיחה תוסר מטאב "שיחות" של הכרטיס ולא תיספר בפגישה של אותו יום. אם השיוך ענה על השאלה "לאיזה בית ספר שייכת השיחה?" — השאלה תחזור.
        </p>
        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onClose} disabled={busy} className="btn-ghost text-sm px-4 py-2">ביטול</button>
          <button type="button" onClick={confirm} disabled={busy}
            className="text-sm px-4 py-2 rounded-xl font-medium text-white bg-red-600 hover:bg-red-700 transition-colors disabled:opacity-60">
            {busy ? "מסיר..." : "אישור"}
          </button>
        </div>
      </div>
    </div>
  );
}

// showMeetingColumn: "שיוך לפגישה" — call.linked_meeting from /my-calls or /calls?include_meetings.
// canLink: offer "שייך שיחה" (defaults to canManage). With canLink but not canManage the menu
// has only that action — the personal area, where every call is the user's own.
// cardName / cardType: the card whose tab this is (with schoolId) — named in "הסר שיוך שיחה".
// onUnlinked(callId, cardId, reopened): a manual link was undone from the personal area;
// reopened = the server's {pending_school_resolution, candidate_schools} (unlinkedCallPatch).
function CallRowBase({ call, onDelete, hideSchoolColumn, hideAdvisorColumn, showMeetingColumn, canManage = true, canLink = canManage, schoolId, cardNoun = "בית הספר", cardName, cardType = "school", onLinked, onUnlinked }) {
  const { openCallNote } = useCallNoteWindows();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuAnchorRef = useRef(null);
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [linkModalOpen, setLinkModalOpen] = useState(false);
  const [linkSchools, setLinkSchools] = useState(null);
  // Cards linked from this row since the list was loaded — shown at once, without a reload.
  const [addedCards, setAddedCards] = useState([]);
  // {via, card}: the colleague on the other side already linked this conversation there.
  const [countedNote, setCountedNote] = useState(null);
  const schoolCards = callSchoolCards(call, addedCards);
  const pending = call.pending_school_resolution && !addedCards.some(c => linkAnswersPending(call, c.id));
  const canLinkHere = canLink && !schoolId;
  // The card being unlinked (confirmation open), or null.
  const [unlinkCard, setUnlinkCard] = useState(null);
  const unlinkableCards = schoolId
    ? ((call.unlink_call_ids || []).length ? [{ id: schoolId, name: cardName || "", client_type: cardType }] : [])
    : [...(call.linked_schools || []), ...addedCards].filter((c, i, all) => c.can_unlink && all.findIndex(x => x.id === c.id) === i
      // The card the call certainly belongs to (by its numbers) — undoing changes nothing (as the server rules).
      && !(c.id === call.school_id && !call.school_from_resolution));
  const status = STATUS_LABELS[call.status] || DEFAULT_STATUS;
  const endIso = computeEndTimeIso(call.start_time, call.duration_seconds);
  const advisorLabel = callAdvisorLabel(call);
  const windowTitle = buildWindowTitle(call, advisorLabel);
  const counterpart = counterpartLabels(call, call.counterpart_phone);

  return (
    <>
      {countedNote && <AlreadyCountedModal note={countedNote} onClose={() => setCountedNote(null)} />}
      {unlinkCard && (
        <UnlinkCallModal call={call} card={unlinkCard} schoolTab={!!schoolId} onClose={() => setUnlinkCard(null)}
          onUnlinked={reopened => {
            const cardId = unlinkCard.id;
            setUnlinkCard(null);
            if (schoolId) {
              onDelete?.(call.call_id);
            } else {
              setAddedCards(prev => prev.filter(c => c.id !== cardId));
              onUnlinked?.(call.call_id, cardId, reopened);
            }
          }} />
      )}
      {confirmDelete && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }} dir="rtl">
          <div role="dialog" aria-modal="true" aria-labelledby="delete-call-title" className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-4">
            <h2 id="delete-call-title" className="font-bold text-slate-900">
              {schoolId ? `הסרת שיחה מכרטיס ${cardNoun}` : "מחיקת נתוני שיחה"}
            </h2>
            <p className="text-sm text-slate-600 leading-relaxed">
              {schoolId
                ? `השיחה תוסר מטאב "שיחות" של ${cardNoun} הזה בלבד — היא תישאר מוצגת כרגיל באזור "ניהול"-"שיחות", ובכל כרטיס אחר שהיא משויכת אליו.`
                : "האם אתה בטוח שברצונך למחוק את הסיכום והתמלול השמורים אצלנו לשיחה זו? השיחה עצמה תישאר שמורה במערכת Voicenter — הפעולה מוחקת רק את הנתונים המוצגים כאן."}
            </p>
            <div className="flex gap-2 justify-end">
              <button type="button" onClick={() => setConfirmDelete(false)} className="btn-ghost text-sm px-4 py-2">ביטול</button>
              <button type="button"
                onClick={async () => {
                  try {
                    if (schoolId) {
                      await axios.post(`/calls/calls/${call.call_id}/exclude-from-school`, { school_id: schoolId, mirror_call_ids: call.mirror_call_ids || [] });
                    } else {
                      await axios.delete(`/calls/calls/${call.call_id}`);
                    }
                  } catch { /* non-fatal for UI */ }
                  setConfirmDelete(false);
                  onDelete?.(call.call_id);
                }}
                className="text-sm px-4 py-2 rounded-xl font-medium text-white bg-red-600 hover:bg-red-700 transition-colors">
                {schoolId ? "הסר" : "מחק"}
              </button>
            </div>
          </div>
        </div>
      )}
      {linkModalOpen && (
        linkSchools ? (
          <SchoolPickerModal
            schools={linkSchools}
            title="שיוך שיחה לבית ספר / מחוז / בעלות"
            includeClientEntities
            submittingLabel="משייך..."
            onCancel={() => setLinkModalOpen(false)}
            onConfirm={async s => {
              let res;
              try {
                res = await axios.post(`/calls/calls/${call.call_id}/link-school`, { school_id: s.id, call_time: call.start_time });
              } catch (e) {
                // Shown inside the picker (SchoolResultsList), which stays open.
                const detail = e.response?.data?.detail;
                throw new Error(typeof detail === "string" ? detail : "השיוך נכשל — נסו שוב");
              }
              if (res.data?.already_counted_via) setCountedNote({ via: res.data.already_counted_via, card: s.name });
              // Whether this user may undo it: not when a colleague had already linked it (theirs stays).
              const card = { id: s.id, name: s.name, client_type: s.client_type || "school", can_unlink: res.data?.can_unlink !== false };
              setAddedCards(prev => [...prev, card]);
              onLinked?.(call.call_id, card);
              setLinkModalOpen(false);
            }}
          />
        ) : (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: "rgba(15,23,42,0.55)" }} dir="rtl">
            <div role="status" aria-label="טוען בתי ספר" className="glass-card rounded-2xl p-6"><div aria-hidden="true" className="spinner w-6 h-6" /></div>
          </div>
        )
      )}
      <tr className="border-b border-slate-100 hover:bg-slate-50/50 transition-colors group">
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">{formatDate(call.start_time)}</td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap" dir="ltr">{formatTime(call.start_time)}</td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap" dir="ltr">{formatTime(endIso)}</td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">
        {call.direction === "outgoing" ? (
          <span className="inline-flex items-center gap-1">יוצאת<ArrowIcon pointing="left" color="#16a34a" /></span>
        ) : call.direction === "incoming" ? (
          <span className="inline-flex items-center gap-1">נכנסת<ArrowIcon pointing="right" color="#dc2626" /></span>
        ) : (
          <span className="text-slate-500">פנימית</span>
        )}
      </td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">
        <span className="flex items-center gap-1.5">
          <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ background: status.dot }} aria-hidden="true" />
          {status.label}
        </span>
      </td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap" dir="ltr">
        {formatDuration(call.duration_seconds)}
        {call.counted_seconds != null && call.counted_seconds < (call.duration_seconds || 0) && (
          <span className="text-amber-600 text-xs" dir="rtl" title="שיחה זו חופפת לשיחה אחרת של אותו משתמש, ולכן הזמן החופף נספר פעם אחת"> (נספרו {formatDuration(call.counted_seconds)})</span>
        )}
      </td>
      {!hideAdvisorColumn && (
        <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">{advisorLabel}</td>
      )}
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap" dir="ltr">{formatPhone(call.counterpart_phone)}</td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">{counterpart.name || "—"}</td>
      <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">
        {pending
          ? <span className="text-amber-600 text-xs font-medium">ממתין לשיוך</span>
          : (counterpart.role || "—")}
      </td>
      {!hideSchoolColumn && (
        <td className="py-2.5 px-2 text-sm text-slate-700 whitespace-nowrap">
          {schoolCards.length > 0 ? (
            schoolCards.map((card, i) => (
              <span key={card.id}>
                {i > 0 && ", "}
                <Link to={cardPath(card)}
                  title={card.client_type === "school" ? "לחץ למעבר לאזור הפגישות בכרטיס בית הספר." : "לחץ למעבר לכרטיס."}
                  className="text-blue-700 hover:text-blue-900 hover:underline">
                  {card.name}
                </Link>
              </span>
            ))
          ) : pending
            ? <span className="text-amber-600 text-xs font-medium">ממתין לשיוך</span>
            : (call.school_name || "—")}
        </td>
      )}
      {showMeetingColumn && <LinkedMeetingCell meeting={call.linked_meeting} />}
      <td className="py-2.5 px-2 text-center">
        {call.ai_summary ? (
          <button type="button"
            onClick={() => openCallNote({ windowLabel: "סיכום שיחה", title: windowTitle, kind: "summary", text: call.ai_summary })}
            className="text-slate-400 hover:text-blue-600 transition-colors text-base leading-none" aria-label="הצג סיכום שיחה">
            📝
          </button>
        ) : (
          <span className="text-slate-300 text-xs">—</span>
        )}
      </td>
      <td className="py-2.5 px-2 text-center">
        {call.ai_transcript_available ? (
          <button type="button"
            onClick={() => openCallNote({ windowLabel: "תמלול שיחה", title: windowTitle, kind: "transcript", callId: call.call_id, callTime: call.start_time })}
            className="text-slate-400 hover:text-blue-600 transition-colors text-base leading-none" aria-label="הצג תמלול שיחה">
            📝
          </button>
        ) : (
          <span className="text-slate-300 text-xs">—</span>
        )}
      </td>
      <td className="py-2.5 px-2 text-center">
        {(canManage || canLinkHere || unlinkableCards.length > 0) && (
        <button ref={menuAnchorRef} type="button" onClick={() => setMenuOpen(v => !v)} aria-label="פעולות נוספות"
          aria-haspopup="menu" aria-expanded={menuOpen}
          className="text-slate-400 hover:text-slate-700 transition-colors text-base leading-none px-1.5">
          ⋮
        </button>
        )}
        {menuOpen && (
            <RowActionsMenu anchorRef={menuAnchorRef} onClose={closeMenu} className="min-w-[160px]">
              {canLinkHere && (
                <button type="button"
                  onClick={async () => {
                    setMenuOpen(false);
                    setLinkModalOpen(true);
                    if (!linkSchools) {
                      try {
                        const res = await axios.get("/schools/");
                        setLinkSchools((res.data || []).filter(s => s.status !== "deleted"));
                      } catch {
                        setLinkSchools([]);
                      }
                    }
                  }}
                  className="w-full text-right px-4 py-2 text-sm text-slate-700 hover:bg-slate-50 transition-colors">
                  שייך שיחה
                </button>
              )}
              {unlinkableCards.map(card => (
                <button key={card.id} type="button"
                  onClick={() => { setMenuOpen(false); setUnlinkCard(card); }}
                  className="w-full text-right px-4 py-2 text-sm text-slate-700 hover:bg-slate-50 transition-colors">
                  {unlinkableCards.length > 1 ? `הסר שיוך מ־${card.name}` : "הסר שיוך שיחה"}
                </button>
              ))}
              {canManage && (
                <button type="button"
                  onClick={() => { setMenuOpen(false); setConfirmDelete(true); }}
                  className="w-full text-right px-4 py-2 text-sm text-red-600 hover:bg-red-50 transition-colors">
                  {schoolId ? `הסר שיחה מכרטיס ${cardNoun}` : "מחק נתוני שיחה"}
                </button>
              )}
            </RowActionsMenu>
        )}
      </td>
      </tr>
    </>
  );
}

export const CallRow = memo(CallRowBase);
