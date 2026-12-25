import { useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import {
  ACADEMIC_MONTHS, MAX_PER_MONTH, MONTH_SHORT, PLAN_TYPE_LABELS, RHYTHMS, SEPARATE_KEY, SEPARATE_LABEL,
  allocationGap, normalizePlan, spreadPlan, typeTotal,
} from "../../constants/meetingPlan";
import { EMPTY_RULE, cleanRule, firstMissing, ruleSummary } from "../../constants/meetingRules";
import MeetingRulesEditor from "./MeetingRulesEditor";
import { FIXED_ROLE_OPTIONS, PARTICIPANTS_KEY, normalizeParticipants, resolveExtra } from "../../constants/meetingParticipants";
import { resolveMeetingCoordinatorForSlot, slotsForSchool } from "../meetings/meetingCoordinatorSlots";

// One column per meeting type on a wide screen; a narrow one keeps them stacked.
const MODAL_WIDTH = { 1: "max-w-3xl", 2: "max-w-6xl", 3: "max-w-[96rem]" };
const SIDE_BY_SIDE = { 2: "lg:grid-cols-2", 3: "lg:grid-cols-3" };

const itemId = item => (typeof item === "string" ? item : `extra:${item.name}`);

// The card's name(s) behind a fixed participant, for the chip — "" when the card has none.
function chipNames(school, item) {
  if (!school || typeof item !== "string") return "";
  const role = FIXED_ROLE_OPTIONS.find(o => o.value === item);
  const main = school[role?.nameField];
  const chativa = item === "finance_contact" ? school.finance_contact_chativa_name : school[`${item}_chativa_name`];
  const sameField = item === "finance_contact" ? "finance_same_person" : `${item}_same_person`;
  const both = school.stage === "sheshshnati" && !school[sameField] && chativa;
  return [main, both ? chativa : null].filter(Boolean).join(" / ");
}

// "תוכנית עבודה" editor — per service type, how many meetings in each month of the academic
// year, with one-click rhythms and "לפי ההקצאה". Used by the school card, the admin edit modal,
// AddSchoolPage and the admin table's bulk edit.
// types = which service types to edit — on a school card all of its types (planTypesForCard).
// With both גפן and שוטף it also asks "פגישות גפן ושוטף נקבעות בנפרד" (plan.gefen_current_separate;
// a bulk edit applies it only when touched — "separate" in touchedTypes).
// allocations = {gefen: n, ...} for the "לפי ההקצאה" button and the gap warning.
// bulk = editing many schools at once: "לפי ההקצאה" then means each school's own allocation, so a
// row in that mode has no months of its own — onSave(plan, allocationTypes, touchedTypes) gets the
// list, plus which types were changed at all (a bulk edit applies only those).
// 🏫 under a chosen month = one of that month's meetings must be in person (plan.physical) — it only
// informs the rounds, which pre-mark in-person schools for the manager to confirm; nothing is booked.
// "משתתפים קבועים" (plan.participants, constants/meetingParticipants.js) per type, at the top of its
// section: who a booking link "לפי המשתתפים הקבועים בכרטיס" invites. school = the card's row (its
// contacts, for names and extra contacts; none in bulk). inheritedParticipants / inheritedFromYear =
// what the year carries from an earlier one when its plan has none — written for this year only when
// changed ("participants:<type>" in touchedTypes).
export default function MeetingPlanModal({ types, plan, askSeparate, allocations = {}, title, academicYear, bulk = false, saving = false, error = "", saveLabel = "שמור", school = null, inheritedParticipants = null, inheritedFromYear = null, onSave, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [draft, setDraft] = useState(() => {
    const out = {};
    for (const t of types) out[t] = { ...(plan?.[t] || {}) };
    return out;
  });
  const [physical, setPhysical] = useState(() => {
    const out = {};
    for (const t of types) out[t] = new Set(plan?.physical?.[t] || []);
    return out;
  });
  // The year's own participants, else what it inherits (shown with a note until changed).
  const ownParticipants = plan?.[PARTICIPANTS_KEY];
  const baseParticipants = ownParticipants || (bulk ? null : inheritedParticipants) || {};
  const inherited = !bulk && !ownParticipants && !!inheritedParticipants && !!inheritedFromYear;
  const [people, setPeople] = useState(() => {
    const out = {};
    for (const t of types) out[t] = [...(baseParticipants[t] || [])];
    return out;
  });
  const [fromAllocation, setFromAllocation] = useState(() => new Set());
  const [touched, setTouched] = useState(() => new Set());
  // null = follows the org's rule. One rule per school, for all its service types.
  const [rules, setRules] = useState(plan?.rules?.count_by ? plan.rules : null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [separate, setSeparate] = useState(!!plan?.[SEPARATE_KEY]);
  // askSeparate overrides it where `types` aren't the school's own (the admin table lists all three).
  const asksSeparate = askSeparate ?? (types.includes("gefen") && types.includes("current"));
  const [ruleMissing, setRuleMissing] = useState(null);

  function changeRules(next) { touch("rules"); setRuleMissing(null); setRules(next); }

  function touch(type) { setTouched(s => new Set(s).add(type)); }
  function setMonths(type, months) {
    touch(type);
    setDraft(d => ({ ...d, [type]: months }));
    setFromAllocation(s => { const n = new Set(s); n.delete(type); return n; });
  }
  function setCell(type, month, n) {
    setMonths(type, { ...draft[type], [month]: Math.min(Math.max(0, n), MAX_PER_MONTH) });
    if (n <= 0) setPhysical(p => { const s = new Set(p[type]); s.delete(month); return { ...p, [type]: s }; });
  }
  function togglePerson(type, item) {
    touch(`participants:${type}`);
    setPeople(p => {
      const list = p[type] || [];
      const id = itemId(item);
      return { ...p, [type]: list.some(i => itemId(i) === id) ? list.filter(i => itemId(i) !== id) : [...list, item] };
    });
  }
  function togglePhysical(type, month) {
    touch(type);
    setPhysical(p => {
      const s = new Set(p[type]);
      if (s.has(month)) s.delete(month); else s.add(month);
      return { ...p, [type]: s };
    });
  }

  function save() {
    const missing = rules && touched.has("rules") ? firstMissing(rules) : null;
    if (missing) { setRuleMissing(missing); setRulesOpen(true); return; }
    // Types not edited here keep their months; edited ones are replaced.
    const merged = { ...(plan || {}), physical: { ...(plan?.physical || {}) } };
    for (const t of types) {
      merged[t] = fromAllocation.has(t) ? {} : draft[t];
      merged.physical[t] = fromAllocation.has(t) ? [] : [...physical[t]];
    }
    merged.rules = rules && touched.has("rules") ? cleanRule(rules) : rules;
    if (asksSeparate) merged[SEPARATE_KEY] = separate;
    // Participants are written only when changed here — otherwise the year keeps inheriting.
    const changedPeople = types.filter(t => touched.has(`participants:${t}`));
    if (changedPeople.length) {
      const next = { ...baseParticipants };
      for (const t of changedPeople) next[t] = people[t];
      merged[PARTICIPANTS_KEY] = normalizeParticipants(next);
    }
    onSave(normalizePlan(merged), [...fromAllocation], [...new Set([...touched, ...fromAllocation])]);
  }

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="meeting-plan-title" onKeyDown={handleKeyDown}
        className={`bg-white rounded-2xl shadow-2xl w-full ${MODAL_WIDTH[Math.min(types.length, 3)] || "max-w-3xl"} flex flex-col max-h-[90vh]`}>
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <h2 id="meeting-plan-title" className="font-bold text-slate-800">{title || "תוכנית עבודה"}{academicYear ? ` — ${academicYear}` : ""}</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>

        <div className="px-6 py-4 space-y-5 text-sm overflow-y-auto">
          <p className="text-slate-600">
            כמה פגישות בית הספר צריך בכל חודש. כשיוצרים סבב פגישות לפי תוכנית העבודה, המערכת מבקשת מבית הספר לקבוע את הפגישות שמסומנות כאן.
          </p>
          {bulk && (
            <p className="text-slate-600 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              עריכה של כמה בתי ספר יחד: רק סוג שירות ששינית כאן יוחלף בכל בתי הספר שנבחרו. סוגים שלא נגעת בהם יישארו כמו שהם.
            </p>
          )}
          {/* Several meeting types sit side by side (wider window), so nothing needs scrolling. */}
          <div className={`grid gap-4 items-start ${SIDE_BY_SIDE[Math.min(types.length, 3)] || ""}`}>
          {types.map(type => {
            const label = PLAN_TYPE_LABELS[type];
            const months = draft[type] || {};
            const allocation = allocations[type];
            const byAllocation = fromAllocation.has(type);
            const total = typeTotal({ [type]: months }, type);
            const gap = bulk ? null : allocationGap({ [type]: months }, type, allocation);
            return (
              <fieldset key={type} className="border border-black rounded-xl p-3">
                <legend className="px-1 font-semibold text-slate-700 text-[21px]">{label}</legend>
                <ParticipantsRow type={type} school={school} bulk={bulk} items={people[type] || []}
                  touched={touched.has(`participants:${type}`)} inherited={inherited} inheritedFromYear={inheritedFromYear}
                  academicYear={academicYear} onToggle={item => togglePerson(type, item)} />
                <p className="text-lg font-semibold text-slate-700 mb-1.5">תדירות פגישות</p>
                <div className="flex flex-wrap gap-1.5 mb-3">
                  {RHYTHMS.map(r => (
                    <button key={r.total} type="button" onClick={() => setMonths(type, spreadPlan(r.total))}
                      className="text-xs px-3 py-1 rounded-full border border-slate-300 hover:bg-slate-50">{r.label}</button>
                  ))}
                  {bulk ? (
                    <button type="button" onClick={() => { touch(type); setFromAllocation(s => new Set(s).add(type)); }}
                      className={`text-xs px-3 py-1 rounded-full border ${byAllocation ? "bg-blue-600 border-blue-600 text-white" : "border-slate-300 hover:bg-slate-50"}`}>
                      לפי ההקצאה של כל בית ספר
                    </button>
                  ) : allocation ? (
                    <button type="button" onClick={() => setMonths(type, spreadPlan(allocation))}
                      className="text-xs px-3 py-1 rounded-full border border-blue-300 text-blue-700 hover:bg-blue-50">לפי ההקצאה ({allocation})</button>
                  ) : null}
                  <button type="button" onClick={() => setMonths(type, {})}
                    className="text-xs px-3 py-1 rounded-full border border-slate-300 text-slate-500 hover:bg-slate-50">נקה</button>
                </div>
                {byAllocation ? (
                  <p className="text-slate-600 bg-blue-50 rounded-lg px-3 py-2">
                    לכל בית ספר תיפרס ההקצאה שלו ({label}) באופן שווה על פני השנה. בית ספר בלי הקצאה לא ישתנה.
                  </p>
                ) : (
                  <div className={`grid gap-1 ${types.length > 1 ? "grid-cols-6" : "grid-cols-12"}`}>
                    {/* A month is a toggle (click = one meeting); "+" under a chosen month adds
                        another meeting to it, "−" takes one away (down to one — the toggle clears). */}
                    {ACADEMIC_MONTHS.map(m => {
                      const n = months[m] || 0;
                      const monthName = MONTH_SHORT[m];
                      return (
                        <div key={m} className="flex flex-col items-center gap-1">
                          <button type="button" aria-pressed={n > 0}
                            aria-label={`${label} — ${monthName}: ${n ? `${n} פגישות` : "ללא פגישה"}`}
                            onClick={() => setCell(type, m, n ? 0 : 1)}
                            className={`w-full rounded-lg border py-2 text-xs font-medium transition-colors ${
                              n ? "bg-blue-600 border-blue-600 text-white" : "border-slate-200 text-slate-600 hover:bg-slate-50"}`}>
                            {monthName}
                            {n > 1 && <span className="block text-[11px] font-bold">×{n}</span>}
                          </button>
                          {n > 0 && (
                            <div className="flex items-center gap-0.5">
                              <button type="button" aria-pressed={physical[type].has(m)}
                                onClick={() => togglePhysical(type, m)}
                                aria-label={`${monthName}: ${physical[type].has(m) ? "פגישה פיזית — לחץ לביטול" : "סמן שאחת הפגישות פיזית"}`}
                                title={physical[type].has(m) ? "אחת הפגישות בחודש הזה פיזית" : "סמן שאחת הפגישות בחודש הזה צריכה להיות פיזית"}
                                className={`w-5 h-5 rounded-full border text-[11px] leading-none ${physical[type].has(m) ? "bg-amber-100 border-amber-400" : "border-slate-200 opacity-50 hover:opacity-100"}`}>
                                <span aria-hidden="true">🏫</span>
                              </button>
                              {n > 1 && (
                                <button type="button" onClick={() => setCell(type, m, n - 1)}
                                  aria-label={`הסר פגישה מ${monthName}`}
                                  className="w-5 h-5 rounded-full border border-slate-300 text-slate-600 text-xs leading-none hover:bg-slate-50">−</button>
                              )}
                              <button type="button" onClick={() => setCell(type, m, n + 1)} disabled={n >= MAX_PER_MONTH}
                                aria-label={`הוסף פגישה ב${monthName}`} title="הוסף פגישה נוספת בחודש הזה"
                                className="w-5 h-5 rounded-full border border-blue-300 text-blue-700 text-xs leading-none hover:bg-blue-50 disabled:opacity-40">+</button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
                {!byAllocation && (
                  <p className="text-xs mt-2 text-slate-600">
                    סה״כ {total} פגישות בשנה
                    {gap != null && gap !== 0 && (
                      <span className="text-amber-700"> · ⚠ {gap > 0 ? `${gap} יותר` : `${-gap} פחות`} מההקצאה ({allocation})</span>
                    )}
                    {gap === 0 && <span className="text-green-700"> · תואם להקצאה</span>}
                    {physical[type].size > 0 && <span> · מתוכן {physical[type].size} פיזיות</span>}
                  </p>
                )}
                {!byAllocation && total > 0 && (
                  <p className="text-[11px] mt-1 text-slate-500">
                    <span aria-hidden="true">🏫</span> מתחת לחודש = אחת הפגישות בו צריכה להיות פיזית. בסבב זה רק מסמן את בית הספר כפיזי לאישורך — פגישות פיזיות מוצעות לבית הספר רק בימי השטח של היועץ.
                  </p>
                )}
              </fieldset>
            );
          })}
          </div>
          {asksSeparate && (
            <div className="border border-slate-200 rounded-xl p-3">
              <label htmlFor="plan-gefen-current-separate" className="flex items-start gap-2 cursor-pointer">
                <input id="plan-gefen-current-separate" type="checkbox" checked={separate}
                  onChange={e => { touch("separate"); setSeparate(e.target.checked); }}
                  aria-describedby="plan-gefen-current-separate-help" className="mt-1 w-4 h-4 accent-blue-600" />
                <span>
                  <b className="text-slate-700">{SEPARATE_LABEL}</b>
                  {bulk && !touched.has("separate") && <span className="text-slate-500"> (ללא שינוי)</span>}
                  <span id="plan-gefen-current-separate-help" className="block text-xs text-slate-600 mt-0.5">
                    סמנו אם בית הספר קובע את פגישת הגפן ואת פגישת השוטף בנפרד, למשל כי לכל אחת יש אחראי/ת תיאום אחר/ת.
                    כשמסומן, גם כשאותו יועץ מלווה את שתיהן, בסבבים ובמשימות יתבקשו שתי פגישות נפרדות, וכל אחראי/ת תיאום יקבל/תקבל קישור משלו/ה.
                    כשלא מסומן ואותו יועץ מלווה את שתיהן, מתבקשת פגישה אחת משותפת.
                  </span>
                </span>
              </label>
            </div>
          )}
          <div className="border border-slate-200 rounded-xl">
            <button type="button" aria-expanded={rulesOpen} aria-controls="plan-rules" onClick={() => setRulesOpen(o => !o)}
              className="w-full flex items-center justify-between gap-2 px-3 py-2 text-right hover:bg-slate-50 rounded-xl">
              <span><b className="text-slate-700">אילו פגישות המערכת סופרת לבית הספר הזה? </b>{bulk && !touched.has("rules") ? "ללא שינוי" : rules ? `נקבע אחרת: ${ruleSummary(rules)}` : "לפי מה שהארגון קבע"}</span>
              <span aria-hidden="true">{rulesOpen ? "▴" : "▾"}</span>
            </button>
            {rulesOpen && (
              <div id="plan-rules" className="border-t border-slate-200 p-3 flex flex-col gap-3">
                <div className="flex flex-wrap gap-2">
                  <button type="button" aria-pressed={!rules && (!bulk || touched.has("rules"))} onClick={() => changeRules(null)}
                    className={`text-xs px-3 py-1.5 rounded-lg border ${!rules && (!bulk || touched.has("rules")) ? "bg-blue-600 border-blue-600 text-white" : "border-slate-300"}`}>לפי מה שהארגון קבע</button>
                  <button type="button" aria-pressed={!!rules} onClick={() => !rules && changeRules({ ...EMPTY_RULE })}
                    className={`text-xs px-3 py-1.5 rounded-lg border ${rules ? "bg-blue-600 border-blue-600 text-white" : "border-slate-300"}`}>לקבוע אחרת לבית הספר הזה</button>
                </div>
                {rules && (
                  <>
                    <p className="text-sm text-slate-600">הבחירה חלה על כל סוגי הפגישות של בית הספר.</p>
                    {ruleMissing && <p role="alert" className="text-sm text-red-600">נשארה שאלה בלי תשובה — היא מסומנת באדום.</p>}
                    <MeetingRulesEditor value={rules} onChange={changeRules} idPrefix="plan-rule" missing={ruleMissing} />
                  </>
                )}
              </div>
            )}
          </div>
          {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        </div>

        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
          <button type="button" onClick={save} disabled={saving}
            className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40">
            {saving ? "שומר..." : saveLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

// "משתתפים קבועים מצד בית הספר" of one type — a chip per person on the card (name on top, role
// under it). A role with nobody on the card isn't offered. The type's meeting coordinator has no
// chip of its own: its person's chip carries a "מתאם/ת פגישות" tag (with the division when it
// coordinates only one division of a six-year school).
function ParticipantsRow({ type, school, bulk, items, touched, inherited, inheritedFromYear, academicYear, onToggle }) {
  const selected = new Set(items.map(itemId));
  const withCard = !bulk && !!school;
  const extras = withCard ? (school.extra_contacts || [])
    .map((c, i) => ({ extra: i, name: (c?.name || "").trim(), role: c?.role }))
    .filter(c => c.name) : [];
  // Saved before and no longer offered — shown so they can be removed: an extra contact that left
  // the card, a role whose person left it, "מתאם/ת פגישות" saved as a role of its own.
  const gone = items.filter(i => typeof i !== "string" && withCard && resolveExtra(school, i) == null);
  const coordinatorTags = withCard ? coordinatorTagsFor(school, type) : {};
  const fixedChips = FIXED_ROLE_OPTIONS
    .filter(o => o.value !== "meeting_coordinator" || selected.has(o.value))
    .map(o => {
      const names = withCard && o.value !== "meeting_coordinator" ? chipNames(school, o.value) : "";
      const missing = withCard && o.value !== "meeting_coordinator" && !names;
      return {
        item: o.value, warn: missing || o.value === "meeting_coordinator",
        top: names || o.label, sub: names ? o.label : missing ? "⚠ אין שם בכרטיס" : "",
        hidden: missing && !selected.has(o.value),
      };
    });
  const chips = [
    ...fixedChips.filter(c => !c.hidden),
    ...extras.map(c => ({ item: { extra: c.extra, name: c.name }, top: c.name, sub: c.role || "איש קשר נוסף" })),
    ...gone.map(i => ({ item: i, top: i.name, sub: "⚠ כבר לא בכרטיס", warn: true })),
  ];
  const headingId = `plan-people-${type}`;
  return (
    <div className="mb-6 pb-6 border-b border-slate-100" role="group" aria-labelledby={headingId}>
      <p id={headingId} className="text-lg font-semibold text-slate-700 mb-1.5">
        משתתפים קבועים מצד בית הספר
        {bulk && !touched && <span className="font-normal text-slate-500"> (ללא שינוי)</span>}
      </p>
      {/* One line per option: checkbox, name, role, and the coordinator tag when there is one. */}
      <ul className="flex flex-col gap-1">
        {chips.map((c, i) => {
          const id = itemId(c.item);
          const on = selected.has(id);
          const tag = coordinatorTags[id];
          const inputId = `plan-people-${type}-${i}`;
          return (
            <li key={id}>
              <label htmlFor={inputId} className={`flex items-center gap-2 text-sm cursor-pointer ${c.warn ? "text-amber-800" : "text-slate-700"}`}>
                <input id={inputId} type="checkbox" checked={on} onChange={() => onToggle(c.item)} className="w-4 h-4 rounded accent-blue-600" />
                <span className="font-medium">{c.top}</span>
                {c.sub && <span className={`text-xs ${c.warn ? "text-amber-700" : "text-slate-500"}`}>{c.sub}</span>}
                {tag && <span className="text-[10px] px-1.5 rounded-full bg-amber-100 text-amber-800">{tag}</span>}
              </label>
            </li>
          );
        })}
      </ul>
      {inherited && !touched && (
        <p className="text-[11px] mt-1 text-blue-700">הועבר מ{inheritedFromYear}. שינוי כאן יחול מ{academicYear || "השנה הזו"} והלאה.</p>
      )}
    </div>
  );
}

// {chip id: tag} — whose chip is the type's meeting coordinator ("מתאם/ת פגישות", plus the division
// when that person coordinates only one division of a six-year school).
function coordinatorTagsFor(school, type) {
  const slots = slotsForSchool(school, type);
  const byChip = {};
  for (const slot of slots) {
    const ref = school.meeting_coordinators?.[slot];
    if (!ref || !resolveMeetingCoordinatorForSlot(school, slot)) continue;
    let id;
    if (ref.startsWith("extra:")) {
      const ec = (school.extra_contacts || [])[Number.parseInt(ref.split(":")[1], 10)];
      id = `extra:${(ec?.name || "").trim()}`;
    } else {
      id = ref.replace(/_chativa$/, "");
    }
    (byChip[id] ||= []).push(slot.endsWith("_tichon") ? "תיכון" : slot.endsWith("_beinayim") ? 'חט"ב' : null);
  }
  const out = {};
  for (const [id, divisions] of Object.entries(byChip)) {
    const partial = divisions.length < slots.length && divisions.every(Boolean);
    out[id] = partial ? `מתאם/ת פגישות ${divisions.join(" + ")}` : "מתאם/ת פגישות";
  }
  return out;
}
