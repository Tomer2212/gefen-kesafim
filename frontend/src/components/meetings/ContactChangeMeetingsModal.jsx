import { useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// Asked BEFORE a contact save that takes an email off the card while that contact is still a
// participant of a future meeting (POST /schools/{id}/meetings/contact-change-preview). A
// participant is a snapshot of the contact, so without this the old contact keeps getting the
// day-before reminder and the Outlook invite (school 541268, 2026-12-21). Every meeting must be
// answered; "ביטול שינויים" saves nothing and returns to editing.

function formatDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y.slice(2)}`;
}

// Each choice has its own color, light until picked and solid once picked.
const TONES = {
  keep: { idle: "bg-slate-50 border-slate-300 text-slate-800 hover:bg-slate-100", active: "bg-slate-700 border-slate-700 text-white" },
  replace: { idle: "bg-blue-50 border-blue-300 text-blue-900 hover:bg-blue-100", active: "bg-blue-600 border-blue-600 text-white" },
  remove: { idle: "bg-rose-50 border-rose-300 text-rose-900 hover:bg-rose-100", active: "bg-rose-600 border-rose-600 text-white" },
};

function ChoiceButton({ active, onClick, tone, label, note }) {
  const cls = active ? TONES[tone].active : TONES[tone].idle;
  return (
    <button type="button" aria-pressed={active} onClick={onClick}
      className={`flex-1 min-w-0 flex flex-col items-center gap-0.5 px-3 py-2 rounded-xl border-2 text-sm font-semibold transition-colors ${cls}`}>
      <span>{label}</span>
      <span className={`text-xs font-normal break-all ${active ? "opacity-90" : "opacity-75"}`}>{note}</span>
    </button>
  );
}

const keyOf = item => `${item.meeting_id}|${(item.participant.email || "").toLowerCase()}`;

// What to send after the save: "keep" changes nothing, so it isn't sent.
export function contactChangeDecisions(items, choices) {
  return items
    .filter(it => choices[keyOf(it)] && choices[keyOf(it)] !== "keep")
    .map(it => ({ meeting_id: it.meeting_id, email: it.participant.email, action: choices[keyOf(it)] }));
}

// Applies the answers right after the save. Returns an error message, or "" on success.
export async function applyContactChangeDecisions(schoolId, decisions) {
  if (!decisions?.length) return "";
  try {
    await axios.post(`/schools/${schoolId}/meetings/contact-change-decisions`, { decisions });
    return "";
  } catch (err) {
    const detail = err?.response?.data?.detail;
    const reason = (typeof detail === "string" ? detail : detail?.message) || "נסו שוב מתוך הפגישה עצמה.";
    return `הפרטים נשמרו, אבל המשתתפים בפגישות לא עודכנו: ${reason}`;
  }
}

// Asks the server which future meetings a save would leave inviting a removed email. A failed
// check never blocks the save (returns []).
export async function previewContactChange(schoolId, changes) {
  try {
    const res = await axios.post(`/schools/${schoolId}/meetings/contact-change-preview`, { changes });
    return res.data?.items || [];
  } catch (err) {
    console.warn("contact-change preview failed — saving without the window:", err?.response?.status, err?.message);
    return [];
  }
}

// `schoolName`: names the school when the window opens outside its card (the Excel import).
// `cancelHint`: what "ביטול שינויים" does there.
export function ContactChangeMeetingsModal({ items, onConfirm, onCancel, confirmLabel = "שמור", schoolName, cancelHint = "חוזרים לעריכה בלי לשמור." }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [choices, setChoices] = useState({});
  const allAnswered = items.every(it => choices[keyOf(it)]);
  const several = items.length > 1;

  function choose(item, action) {
    setChoices(prev => ({ ...prev, [keyOf(item)]: action }));
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/30 backdrop-blur-sm" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="contact-change-meetings-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl p-6 w-full max-w-2xl flex flex-col gap-4 max-h-[85vh]">
        <h2 id="contact-change-meetings-title" className="text-base font-bold text-slate-800">
          {several ? "איש קשר משתתף בפגישות עתידיות" : "איש הקשר משתתף בפגישה עתידית"}
          {schoolName ? ` — ${schoolName}` : ""}
        </h2>
        <div className="flex flex-col gap-3 overflow-y-auto">
          {items.map(it => {
            const choice = choices[keyOf(it)];
            return (
              <div key={keyOf(it)} className={`flex flex-col gap-3 ${several ? "border border-slate-200 rounded-xl p-3" : ""}`}>
                <p className="text-sm text-slate-800">
                  <span className="font-semibold">{it.participant.name || it.participant.email}</span>{" "}
                  (<span dir="ltr">{it.participant.email}</span>) מוזמן לפגישה
                  ב-<span className="font-semibold">{formatDate(it.meeting_date)}</span>
                  {it.start_time ? ` בשעה ${it.start_time.slice(0, 5)}` : ""}, אבל המייל הזה כבר לא בכרטיס.
                </p>
                <p className="text-sm text-slate-600">מי יקבל את התזכורת ואת הזימון לפגישה?</p>
                <div className="flex flex-nowrap gap-2">
                  <ChoiceButton active={choice === "keep"} tone="keep" onClick={() => choose(it, "keep")}
                    label="השאר את המייל הקודם" note="הוא ימשיך לקבל אותם" />
                  {it.replacement && (
                    <ChoiceButton active={choice === "replace"} tone="replace" onClick={() => choose(it, "replace")}
                      label="עבור למייל החדש" note={<span dir="ltr">{it.replacement.email}</span>} />
                  )}
                  <ChoiceButton active={choice === "remove"} tone="remove" onClick={() => choose(it, "remove")}
                    label="הסר מהפגישה" note="אף אחד במקומו" />
                </div>
              </div>
            );
          })}
        </div>
        <div className="flex flex-col items-center gap-1">
          <div className="flex gap-3 justify-center">
            <button type="button" onClick={() => onConfirm(contactChangeDecisions(items, choices))} disabled={!allAnswered}
              className="px-6 py-2 rounded-full bg-blue-600 hover:bg-blue-700 disabled:bg-slate-300 text-white text-sm font-semibold transition-colors">
              {confirmLabel}
            </button>
            <button type="button" onClick={onCancel}
              className="px-6 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-700 text-sm font-semibold transition-colors">
              ביטול שינויים
            </button>
          </div>
          <span className="text-xs text-slate-500">
            {!allAnswered ? `יש לבחור תשובה ${several ? "לכל פגישה" : "לפגישה"}. ` : ""}"ביטול שינויים" — {cancelHint}
          </span>
        </div>
      </div>
    </div>
  );
}
