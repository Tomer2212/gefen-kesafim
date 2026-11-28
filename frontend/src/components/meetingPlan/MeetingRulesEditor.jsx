import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import {
  MAX_RULE_MINUTES, PAST_ACTIONS, PAST_STATUSES, RULE_PARTS, cleanRule, isRuleComplete, ruleSentences,
} from "../../constants/meetingRules";

// "מה נחשב פגישה בתוכנית העבודה של בית הספר?" — the questions of a rule (constants/meetingRules.js),
// for the org ("הגדרות"), one school (MeetingPlanModal) and one round (RoundSetupScreen). Written for
// someone who has never seen the system: one question at a time, an example, what will happen.
// showPreview = what the choice means for this year's meetings (managers only, nothing is saved).
function clampMinutes(v) {
  return Math.min(Math.max(0, Math.round(Number(v) || 0)), MAX_RULE_MINUTES);
}

export function RulesIntro() {
  return (
    <div className="flex flex-col gap-2 text-sm text-slate-700 leading-relaxed">
      <p>
        בכרטיס של כל בית ספר יש <b>תוכנית עבודה</b>: באילו חודשים צריך לקיים איתו פגישה. כשיוצרים <b>סבב פגישות חדש</b>,
        המערכת בודקת אילו פגישות מהתוכנית כבר התקיימו, ואילו עוד צריך לקבוע.
      </p>
      <p>
        <b>הבעיה:</b> לפעמים יועצים רושמים כפגישה גם שיחה קצרה של כמה דקות. המערכת עלולה לחשוב שהפגישה מהתוכנית כבר התקיימה,
        ובית הספר לא יקבל בקשה לקבוע אותה.
      </p>
      <p><b>לכן צריך לקבוע:</b> אילו פגישות המערכת תספור.</p>
    </div>
  );
}

function HelpDialog({ onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const items = [
    ["על מה הבחירה משפיעה?", "רק על סבבים שתיצרו מעכשיו, גם כשבוחרים בהם אותו מספר פגישות לכל בתי הספר. סבבים שכבר קיימים לא ישתנו. פגישות לא נמחקות ולא משתנות."],
    ["אפשר לקבוע אחרת לבית ספר מסוים?", "כן, בתוכנית העבודה שבכרטיס שלו. אפשר גם לשנות לסבב אחד בלבד."],
    ["אפשר זמן שונה לגפן ולשוטף?", "כן. בוחרים \"רק פגישה של לפחות...\", ומסמנים \"זמן שונה לכל סוג פגישה\"."],
    ["ומה עם פגישה שבית הספר קבע דרך קישור ששלחתם?", "היא נספרת, לא משנה כמה זמן נמשכה."],
    ["מה זה \"הזמן שהושקע בפועל\"?", "שיחות הטלפון שהמערכת מדדה, ועוד עבודה שהיועץ רשם בעצמו. אם לא נמדד כלום, המערכת בודקת לפי שעת ההתחלה ושעת הסיום שנרשמו."],
    ["מתי תישאלו שאלות?", "רק לפני שיוצרים סבב. אחרי שהסבב נוצר, המערכת סופרת לבד."],
    ["בחרתם \"לפי סך כל הזמן\"?", "זמן הפגישה המלאה נלקח מ\"זמן לפגישה\" בכרטיס בית הספר. אם לא מולא, המערכת תספור לפי מספר הפגישות ותכתוב לכם."],
  ];
  return createPortal(
    <div className="fixed inset-0 z-[95] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="rules-help-title" onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-xl max-h-[85vh] flex flex-col">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="rules-help-title" className="font-bold text-slate-800">הסבר נוסף</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>
        <dl className="px-6 py-4 overflow-y-auto flex flex-col gap-4 text-sm">
          {items.map(([q, a]) => (
            <div key={q}>
              <dt className="font-bold text-slate-800">{q}</dt>
              <dd className="text-slate-700 mt-0.5 leading-relaxed">{a}</dd>
            </div>
          ))}
        </dl>
      </div>
    </div>,
    document.body,
  );
}

function Option({ name, checked, onSelect, title, children }) {
  return (
    <label className={`flex items-start gap-2.5 rounded-xl border px-3 py-2.5 cursor-pointer ${checked ? "border-blue-600 bg-blue-50" : "border-slate-300 hover:bg-slate-50"}`}>
      <input type="radio" name={name} checked={checked} onChange={onSelect} className="accent-blue-600 mt-1" />
      <span className="text-sm"><b>{title}</b>{children && <span className="block text-slate-600 mt-0.5 leading-relaxed">{children}</span>}</span>
    </label>
  );
}

function Example({ children }) {
  return <p className="text-sm text-slate-600 bg-slate-50 rounded-lg px-3 py-2 leading-relaxed"><b>לדוגמה: </b>{children}</p>;
}

export default function MeetingRulesEditor({ value, onChange, idPrefix, showPreview = false, missing = null }) {
  const [preview, setPreview] = useState(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [byPart, setByPart] = useState(Object.keys(value.min_by_part || {}).length > 0);
  const complete = isRuleComplete(value);
  const key = complete ? JSON.stringify(cleanRule(value)) : null;
  useEffect(() => {
    if (!showPreview || !key) return;
    let stale = false;
    const timer = setTimeout(() => {
      axios.post("/org-settings/meeting-rules/preview", { rule: JSON.parse(key) })
        .then(r => { if (!stale) setPreview(r.data); })
        .catch(() => { if (!stale) setPreview(null); });
    }, 600);
    return () => { stale = true; clearTimeout(timer); };
  }, [key, showPreview]);

  const set = patch => onChange({ ...value, ...patch });
  const askTime = value.count_by === "min" || value.count_by === "time";
  const past = value.past_status || {};
  const num = { time: 2, past: askTime ? 3 : 2, before: askTime ? 4 : 3 };
  const box = n => `flex flex-col gap-2.5 ${missing === n ? "border-2 border-red-400 rounded-xl p-3" : ""}`;
  const legend = "text-base font-bold text-slate-800 mb-2";

  return (
    <div className="flex flex-col gap-6">
      <button type="button" onClick={() => setHelpOpen(true)} className="text-sm text-blue-700 hover:underline w-fit">הסבר נוסף</button>

      <fieldset className={box(1)}>
        <legend className={legend}>1. אילו פגישות לספור?</legend>
        <Option name={`${idPrefix}-count`} checked={value.count_by === "all"} onSelect={() => set({ count_by: "all" })} title="כל פגישה שרשומה במערכת">גם אם נמשכה דקה.</Option>
        <Option name={`${idPrefix}-count`} checked={value.count_by === "min"} onSelect={() => set({ count_by: "min" })} title="רק פגישה שנמשכה מספיק זמן">פגישה קצרה יותר לא תיספר, ובית הספר עדיין יקבל בקשה לקבוע פגישה.</Option>
        {value.count_by === "min" && (
          <div className="flex flex-col gap-2 pr-8">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <label htmlFor={`${idPrefix}-min`}>לפחות</label>
              <input id={`${idPrefix}-min`} type="number" min="1" max={MAX_RULE_MINUTES} value={value.min_minutes || ""}
                onChange={e => set({ min_minutes: clampMinutes(e.target.value) })}
                className="w-20 text-center text-base border border-slate-400 rounded-md py-1" />
              <span>דקות</span>
            </div>
            <label className="flex items-center gap-2 cursor-pointer w-fit text-sm">
              <input type="checkbox" checked={byPart} className="accent-blue-600"
                onChange={e => { setByPart(e.target.checked); if (!e.target.checked) set({ min_by_part: {} }); }} />
              זמן שונה לכל סוג פגישה
            </label>
            {byPart && (
              <div className="flex flex-wrap gap-4">
                {RULE_PARTS.map(([k, label]) => (
                  <span key={k} className="flex items-center gap-1.5 text-sm">
                    <label htmlFor={`${idPrefix}-min-${k}`}>{label}</label>
                    <input id={`${idPrefix}-min-${k}`} type="number" min="0" max={MAX_RULE_MINUTES}
                      value={value.min_by_part?.[k] ?? ""} placeholder={String(value.min_minutes || 0)}
                      onChange={e => {
                        const next = { ...(value.min_by_part || {}) };
                        if (e.target.value === "") delete next[k]; else next[k] = clampMinutes(e.target.value);
                        set({ min_by_part: next });
                      }}
                      className="w-20 text-center border border-slate-400 rounded-md py-1" />
                    <span>דקות</span>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
        <Option name={`${idPrefix}-count`} checked={value.count_by === "time"} onSelect={() => set({ count_by: "time" })} title="לפי סך כל הזמן">מחברים את הזמן של כל הפגישות, ובודקים לכמה פגישות מלאות הוא מספיק.</Option>
        {value.count_by === "time" && (
          <div className="flex flex-col gap-2 pr-8">
            <Example>תכננתם 2 פגישות של שעה וחצי. התקיימה פגישה של 3 שעות, ועוד אחת של 5 דקות. ביחד זה מספיק ל־2 פגישות.</Example>
            <span className="text-sm font-bold">ואם הייתה רק פגישה אחת, של 3 שעות?</span>
            <div className="grid sm:grid-cols-2 gap-2">
              <Option name={`${idPrefix}-long`} checked={value.long_meeting === "cap"} onSelect={() => set({ long_meeting: "cap" })} title="לספור פגישה אחת" />
              <Option name={`${idPrefix}-long`} checked={value.long_meeting === "time"} onSelect={() => set({ long_meeting: "time" })} title="לספור 2 פגישות" />
            </div>
          </div>
        )}
      </fieldset>

      {askTime && (
        <fieldset className={box(2)}>
          <legend className={legend}>{num.time}. לפי איזה זמן לבדוק?</legend>
          <Option name={`${idPrefix}-length`} checked={value.length_by === "planned"} onSelect={() => set({ length_by: "planned" })} title="הזמן שנרשם">משעת ההתחלה עד שעת הסיום של הפגישה.</Option>
          <Option name={`${idPrefix}-length`} checked={value.length_by === "actual"} onSelect={() => set({ length_by: "actual" })} title="הזמן שהושקע בפועל">שיחות הטלפון שנמדדו, ועבודה נוספת שהיועץ רשם. אם לא נמדד כלום, נבדוק לפי הזמן שנרשם.</Option>
          <Example>
            נרשמה פגישה מ־10:00 עד 11:00, ונמדדו בה 12 דקות. לפי הזמן שנרשם זו <b>שעה</b>. לפי הזמן בפועל אלה <b>12 דקות</b>
            {value.count_by === "min" && <>, ומכיוון שאולי חלק מהפגישה היה בזום, <b>נשאל אתכם</b> לפני יצירת הסבב אם לספור אותה</>}.
          </Example>
        </fieldset>
      )}

      <fieldset className={box(3)}>
        <legend className={legend}>{num.past}. התאריך של הפגישה עבר, והיא לא מסומנת "בוצעה". מה לעשות?</legend>
        <div className="overflow-x-auto">
          <table className="w-full text-sm border border-slate-200">
            <thead className="bg-slate-50">
              <tr>
                <th scope="col" className="text-right px-3 py-2">מה רשום ליד הפגישה</th>
                {PAST_ACTIONS.map(([a, l]) => <th key={a} scope="col" className="px-2 py-2 font-semibold">{l}</th>)}
              </tr>
            </thead>
            <tbody>
              {PAST_STATUSES.map(s => (
                <tr key={s.value} className={`border-t border-slate-200 ${missing === 3 && !past[s.value] ? "bg-red-50" : ""}`}>
                  <th scope="row" className="text-right px-3 py-2 font-normal"><b>{s.label}</b>{s.hint && <span className="block text-slate-600">{s.hint}</span>}</th>
                  {PAST_ACTIONS.map(([a, l]) => (
                    <td key={a} className="text-center">
                      <label className="block py-2 cursor-pointer">
                        <span className="sr-only">{`${s.label}: ${l}`}</span>
                        <input type="radio" name={`${idPrefix}-past-${s.value}`} checked={past[s.value] === a} className="accent-blue-600 w-4 h-4"
                          onChange={() => set({ past_status: { ...past, [s.value]: a } })} />
                      </label>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {past.postponed === "count" && <p className="text-sm text-amber-800">⚠ פגישה שנדחתה בדרך כלל נקבעת למועד אחר. אם תספרו גם אותה, אותה פגישה עלולה להיספר פעמיים.</p>}
        {(past.cancelled === "ask" || past.cancelled_reviewed === "ask") && <p className="text-sm text-amber-800">⚠ כל פגישה שבוטלה תופיע לכם להחלטה לפני כל סבב. אם יש הרבה ביטולים, הרשימה תהיה ארוכה.</p>}
        <ul className="text-sm text-slate-600 list-disc pr-5 leading-relaxed">
          <li><b>לספור:</b> כאילו הפגישה התקיימה.</li>
          <li><b>לא לספור:</b> כאילו לא התקיימה. אם הסבב צריך אותה, בית הספר יקבל בקשה לקבוע.</li>
          <li><b>להציג לי ואחליט:</b> נציג לכם את הפגישה לפני יצירת הסבב.</li>
        </ul>
        <p className="text-sm text-slate-600">פגישה שמסומנת "בוצעה", ופגישה שנקבעה לתאריך עתידי, נספרות כרגיל.</p>
      </fieldset>

      <fieldset className={box(4)}>
        <legend className={legend}>{num.before}. ומה אם כבר לפני הסבב יש הבדל מהתוכנית?</legend>
        <Example>תוכננו לבית ספר 3 פגישות עד סוף נובמבר, והתקיימו 2. עכשיו יוצרים סבב לדצמבר.</Example>
        <Option name={`${idPrefix}-before`} checked={value.show_past === false} onSelect={() => set({ show_past: false })} title="לא להתייחס">לבקש רק את הפגישות שתוכננו לתקופת הסבב.</Option>
        <Option name={`${idPrefix}-before`} checked={value.show_past === true} onSelect={() => set({ show_past: true })} title="להציג לי ואני אחליט">למשל: "חסרה פגישה אחת מלפני הסבב. להוסיף לסבב?"</Option>
      </fieldset>

      {complete && (
        <div role="status" className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-slate-800 leading-relaxed">
          <b>מה בחרתם:</b>
          <ul className="list-disc pr-5 mt-1">{ruleSentences(value).map(t => <li key={t}>{t}</li>)}</ul>
          <p className="mt-1"><b>פגישה לא תתווסף לסבב ולא תרד ממנו בלי אישור שלכם.</b></p>
          {showPreview && preview && preview.total > 0 && (
            <p className="mt-2 pt-2 border-t border-blue-200">
              לפי הבחירה הזו, מתוך {preview.total} הפגישות של השנה שהתאריך שלהן עבר: <b>{preview.counted}</b> ייספרו, {preview.not_counted} לא ייספרו
              {preview.ask > 0 && <>, ועל {preview.ask} נשאל אתכם אם הן נוגעות לסבב שתיצרו</>}.
              {preview.by_time && " (הזמן של פגישות קצרות עדיין מצטרף לסך הכול.)"}
            </p>
          )}
        </div>
      )}
      {helpOpen && <HelpDialog onClose={() => setHelpOpen(false)} />}
    </div>
  );
}
