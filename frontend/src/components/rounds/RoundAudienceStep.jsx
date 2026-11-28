import { useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import ConditionGroupsEditor from "../tasks/ConditionGroupsEditor";
import { useNarrow } from "./roundsShared";

// "בתי ספר" step of RoundSetupScreen: the filter, who is in and who isn't — each with its reason
// (POST /rounds/audience-explain) — and moving any school by hand. Hand changes are kept apart from
// the filter (manualAddIds / excludedIds), so changing the filter never undoes them.

function schoolText(s) {
  return `${s.school_name || ""} ${s.symbol || ""} ${s.city || ""} ${s.authority || ""}`;
}

export function reasonsText(reasons) {
  return (reasons || []).map(r => (r.value ? `${r.label}: ${r.value}` : r.label)).join(" · ");
}

function ConfirmAdd({ school, onAdd, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-add-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-md p-6 flex flex-col gap-4 text-sm">
        <h2 id="round-add-title" className="text-lg font-bold text-slate-800">להוסיף את {school.school_name}?</h2>
        <p className="text-slate-700">בית הספר לא עונה על הסינון שקבעתם ({reasonsText(school.reasons)}). להוסיף אותו לסבב בכל זאת?</p>
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl border border-slate-300 text-slate-700 hover:bg-slate-50">ביטול</button>
          <button type="button" onClick={onAdd} className="btn-blue px-4 py-2">להוסיף</button>
        </div>
      </div>
    </div>
  );
}

function SchoolList({ schools, empty, renderNote, action }) {
  const scrollRef = useRef(null);
  const virtualizer = useVirtualizer({
    count: schools.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 62,
    overscan: 10,
    getItemKey: i => schools[i].school_id,
  });
  if (!schools.length) return <p className="px-4 py-6 text-sm text-slate-500 text-center">{empty}</p>;
  return (
    <div ref={scrollRef} className="flex-1 min-h-0 overflow-y-auto">
      <ul className="relative" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map(item => {
          const s = schools[item.index];
          const a = action(s);
          return (
            <li key={item.key} ref={virtualizer.measureElement} data-index={item.index}
              className="absolute inset-x-0 top-0 flex items-center gap-2 px-3 py-2 border-b border-slate-100 text-sm"
              style={{ transform: `translateY(${item.start}px)` }}>
              <span className="flex-1 min-w-0">
                <span className="block font-medium text-slate-800">{s.school_name}</span>
                <span className="block text-xs text-slate-600">{[s.city, s.authority, s.symbol].filter(Boolean).join(" · ")}</span>
                {renderNote(s)}
              </span>
              <button type="button" onClick={a.onClick} aria-label={`${a.label}: ${s.school_name}`}
                className="text-sm px-3 py-1 rounded-lg border border-slate-400 text-slate-800 bg-white hover:bg-slate-50 whitespace-nowrap">{a.label}</button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Panel({ title, hint, collapsed, onToggle, search, children, wide }) {
  if (collapsed) {
    return (
      <button type="button" onClick={onToggle} aria-expanded="false"
        className="w-12 shrink-0 rounded-xl border border-slate-200 bg-slate-50 hover:bg-slate-100 text-sm font-medium text-slate-700 flex items-center justify-center">
        <span style={{ writingMode: "vertical-rl" }}>הצגת {title}</span>
      </button>
    );
  }
  return (
    <section aria-label={title} className={`min-w-0 min-h-0 flex flex-col rounded-xl border border-slate-200 bg-white ${wide ? "flex-[1.5]" : "flex-1"}`}>
      <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-slate-200">
        <h3 className="font-bold text-slate-800">{title}</h3>
        {onToggle && <button type="button" onClick={onToggle} aria-expanded="true" aria-label={`הסתרת ${title}`} className="text-sm text-slate-600 hover:underline">הסתרה</button>}
      </div>
      {hint && <p className="px-3 py-2 text-sm text-slate-600 border-b border-slate-100">{hint}</p>}
      {search && (
        <div className="px-3 py-2 border-b border-slate-100">
          <label htmlFor={search.id} className="sr-only">{search.label}</label>
          <input id={search.id} value={search.value} onChange={e => search.onChange(e.target.value)} placeholder={search.label}
            className="w-full text-sm border border-slate-300 rounded-lg px-3 py-1.5" />
        </div>
      )}
      {children}
    </section>
  );
}

export default function RoundAudienceStep({
  mode, setMode, groups, setGroups, defaultConditions, fieldOptions, allSchools,
  schools, candidates, editing, loading, error, onRetry, manualIds, setManualIds, manualAddIds, setManualAddIds, excludedIds, setExcludedIds,
  attempted,
}) {
  const narrow = useNarrow();
  const [queryAll, setQueryAll] = useState("");
  const [queryIn, setQueryIn] = useState("");
  const [queryOut, setQueryOut] = useState("");
  const [hidden, setHidden] = useState(() => new Set());
  const [tab, setTab] = useState("in");
  const [adding, setAdding] = useState(null);
  const [change, setChange] = useState(null); // what the last filter change did
  const [changeOpen, setChangeOpen] = useState(false);

  const addSet = useMemo(() => new Set(manualAddIds), [manualAddIds]);
  const manualSet = useMemo(() => new Set(manualIds), [manualIds]);
  const { included, others } = useMemo(() => {
    const inn = [], out = [];
    const ids = new Set(candidates.map(s => s.school_id));
    for (const s of schools) {
      (ids.has(s.school_id) && !excludedIds.has(s.school_id) ? inn : out).push(s);
    }
    // Taken out by hand first, then by how few conditions are missing.
    out.sort((a, b) => Number(excludedIds.has(b.school_id)) - Number(excludedIds.has(a.school_id))
      || a.reasons.length - b.reasons.length || (a.school_name || "").localeCompare(b.school_name || "", "he"));
    return { included: inn, others: out };
  }, [schools, candidates, excludedIds]);

  // What a change of the filter did to the list (hand changes don't count).
  const prevMatches = useRef(null);
  useEffect(() => {
    if (!schools.length || mode !== "filter") return;
    const now = new Set(schools.filter(s => s.matches).map(s => s.school_id));
    const before = prevMatches.current;
    prevMatches.current = now;
    if (!before) return;
    const entered = schools.filter(s => now.has(s.school_id) && !before.has(s.school_id));
    const left = schools.filter(s => !now.has(s.school_id) && before.has(s.school_id));
    setChange(entered.length || left.length ? { entered, left } : null);
    setChangeOpen(false);
  }, [schools, mode]);

  const find = (list, own) => {
    const a = queryAll.trim(), b = own.trim();
    return list.filter(s => { const t = schoolText(s); return (!a || t.includes(a)) && (!b || t.includes(b)); });
  };
  const shownIn = find(included, queryIn), shownOut = find(others, queryOut);

  function takeOut(s) {
    if (mode === "manual") setManualIds(prev => prev.filter(id => id !== s.school_id));
    else if (!s.matches && addSet.has(s.school_id)) setManualAddIds(prev => prev.filter(id => id !== s.school_id));
    else setExcludedIds(prev => new Set(prev).add(s.school_id));
  }
  function putIn(s) {
    const wasExcluded = excludedIds.has(s.school_id);
    if (wasExcluded) setExcludedIds(prev => { const next = new Set(prev); next.delete(s.school_id); return next; });
    if (mode === "manual") { if (!manualSet.has(s.school_id)) setManualIds(prev => [...prev, s.school_id]); return; }
    if (addSet.has(s.school_id)) return;
    if (!s.matches) setAdding(s);
    else if (!candidates.some(x => x.school_id === s.school_id)) setManualAddIds(prev => [...prev, s.school_id]);
  }

  const byHand = mode === "filter" ? included.filter(s => !s.matches).length : 0;
  const removed = schools.filter(s => excludedIds.has(s.school_id) && (mode === "manual" ? manualSet.has(s.school_id) : s.matches)).length;

  const candidateSet = new Set(candidates.map(s => s.school_id));
  const newMatches = mode === "filter" ? schools.filter(s => s.matches && !candidateSet.has(s.school_id)).length : 0;
  const isHidden = key => !narrow && hidden.has(key);
  const toggle = key => setHidden(prev => { const next = new Set(prev); next.has(key) ? next.delete(key) : next.add(key); return next; });
  const panels = {
    filter: mode === "filter" && (
      <Panel key="filter" title="סינון" wide collapsed={isHidden("filter")} onToggle={narrow ? null : () => toggle("filter")}>
        <div className="flex-1 min-h-0 overflow-y-auto p-3">
          <ConditionGroupsEditor groups={groups} setGroups={setGroups} fieldOptions={fieldOptions} meetingTypes={[]}
            allSchools={allSchools} allowedTypes={["field"]} goalValueContext="audience"
            defaultGroupConditions={defaultConditions} nonRemovableFields={["client_status"]} />
        </div>
      </Panel>
    ),
    in: (
      <Panel key="in" title={`נכללים בסבב (${included.length})`} collapsed={isHidden("in")} onToggle={narrow ? null : () => toggle("in")}
        search={{ id: "round-in-search", label: "חיפוש ברשימה הזו", value: queryIn, onChange: setQueryIn }}>
        <SchoolList schools={shownIn} empty={included.length ? "אין תוצאות לחיפוש." : "עדיין אין בתי ספר בסבב."}
          action={s => ({ label: mode === "filter" && !s.matches ? "לבטל" : "להוציא", onClick: () => takeOut(s) })}
          renderNote={s => mode === "filter" && !s.matches && <span className="block text-xs text-blue-700">נוסף ידנית · {reasonsText(s.reasons)}</span>} />
      </Panel>
    ),
    out: (
      <Panel key="out" title={`לא נכללים (${others.length})`} collapsed={isHidden("out")} onToggle={narrow ? null : () => toggle("out")}
        hint={mode === "filter" ? "ליד כל בית ספר כתוב מה לא מתאים לסינון. מי שחסר לו תנאי אחד מופיע קודם." : null}
        search={{ id: "round-out-search", label: "חיפוש ברשימה הזו", value: queryOut, onChange: setQueryOut }}>
        <SchoolList schools={shownOut} empty={others.length ? "אין תוצאות לחיפוש." : "כל בתי הספר נכללים בסבב."}
          action={s => ({ label: excludedIds.has(s.school_id) ? "להחזיר" : "להוסיף", onClick: () => putIn(s) })}
          renderNote={s => excludedIds.has(s.school_id)
            ? <span className="block text-xs text-amber-800">הוצא ידנית</span>
            : mode === "filter" && s.reasons.length > 0 && <span className="block text-xs text-slate-600">{reasonsText(s.reasons)}</span>} />
      </Panel>
    ),
  };
  const tabs = [...(mode === "filter" ? [["filter", "סינון"]] : []), ["in", `נכללים (${included.length})`], ["out", `לא נכללים (${others.length})`]];
  const activeTab = tabs.some(t => t[0] === tab) ? tab : "in";

  return (
    <div className="flex flex-col gap-3 h-full min-h-0">
      <p className="text-slate-700">
        {mode === "filter"
          ? "אילו בתי ספר ייכללו בסבב? קבעו סינון, ותראו מיד מי נכנס, מי לא ולמה. אפשר גם להוסיף או להוציא כל בית ספר ידנית."
          : "אילו בתי ספר ייכללו בסבב? הרשימה מתחילה ריקה. הוסיפו לה בתי ספר מהרשימה \"לא נכללים\"."}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-1 border border-slate-300 rounded-lg p-1" role="group" aria-label="איך בוחרים בתי ספר">
          {[["filter", "לפי סינון"], ["manual", "לבחור אחד אחד"]].map(([v, l]) => (
            <button key={v} type="button" aria-pressed={mode === v} onClick={() => { setMode(v); setChange(null); }}
              className={`text-sm px-3 py-1.5 rounded-md font-medium ${mode === v ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-50"}`}>{l}</button>
          ))}
        </div>
        <div className="flex-1 min-w-[220px]">
          <label htmlFor="round-all-search" className="sr-only">חיפוש בכל הרשימות</label>
          <input id="round-all-search" value={queryAll} onChange={e => setQueryAll(e.target.value)} placeholder="חיפוש בכל הרשימות: שם, סמל, עיר או בעלות"
            className="w-full text-sm border border-slate-300 rounded-lg px-3 py-2" />
        </div>
      </div>
      {queryAll.trim() && (
        <p role="status" className="text-sm text-slate-700">נמצאו {shownIn.length} ברשימה "נכללים" ו־{shownOut.length} ברשימה "לא נכללים".</p>
      )}
      {error ? (
        <p role="alert" className="text-sm text-red-700 bg-red-50 rounded-lg px-3 py-2">
          טעינת בתי הספר נכשלה. <button type="button" onClick={onRetry} className="underline font-medium">לנסות שוב</button>
        </p>
      ) : (
        <div role="status" className="text-sm rounded-lg bg-blue-50 border border-blue-200 px-3 py-2">
          {loading && <span className="text-slate-600">{schools.length ? "מעדכן את הרשימה... " : "טוען את בתי הספר..."}</span>}
          {!!schools.length && <>
            <b>{included.length} בתי ספר בסבב</b>
            {mode === "filter" && <>: {included.length - byHand} לפי הסינון{byHand > 0 && (byHand === 1 ? ", אחד נוסף ידנית" : `, ${byHand} נוספו ידנית`)}</>}. {removed > 0 && (removed === 1 ? "אחד הוצא ידנית." : `${removed} הוצאו ידנית.`)}
          </>}
          {change && !loading && (
            <span className="block mt-1">
              הסינון השתנה: {change.entered.length} נכנסו, {change.left.length} יצאו.{" "}
              <button type="button" aria-expanded={changeOpen} onClick={() => setChangeOpen(o => !o)} className="text-blue-700 underline">{changeOpen ? "הסתרה" : "מי?"}</button>
              {changeOpen && (
                <span className="block max-h-32 overflow-y-auto text-slate-700">
                  {change.entered.length > 0 && <span className="block"><b>נכנסו:</b> {change.entered.map(s => s.school_name).join(", ")}</span>}
                  {change.left.length > 0 && <span className="block"><b>יצאו:</b> {change.left.map(s => s.school_name).join(", ")}</span>}
                </span>
              )}
            </span>
          )}
        </div>
      )}
      {editing && newMatches > 0 && (
        <p role="note" className="text-sm bg-amber-50 text-amber-900 rounded-lg px-3 py-2">
          {newMatches} בתי ספר עונים היום על הסינון, אבל לא ענו עליו כשהסבב נוצר, ולכן הם לא בסבב. כל שינוי שתעשו ברשימה יכניס גם אותם.
        </p>
      )}
      {attempted && !loading && !included.length && <p role="alert" className="text-sm text-red-600">יש לבחור לפחות בית ספר אחד.</p>}
      {!narrow ? (
        <div className={`flex gap-3 flex-1 min-h-[320px] ${loading && schools.length ? "opacity-60" : ""}`}>
          {panels.filter}{panels.in}{panels.out}
        </div>
      ) : <div className="flex flex-col gap-2 h-[70vh] min-h-[420px]">
        <div role="tablist" aria-label="רשימות" className="flex gap-1">
          {tabs.map(([v, l]) => (
            <button key={v} type="button" role="tab" aria-selected={activeTab === v} onClick={() => setTab(v)}
              className={`flex-1 text-sm px-2 py-2 rounded-lg font-medium ${activeTab === v ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-700"}`}>{l}</button>
          ))}
        </div>
        <div className="flex flex-1 min-h-0">{panels[activeTab]}</div>
      </div>}
      {adding && <ConfirmAdd school={adding} onClose={() => setAdding(null)}
        onAdd={() => { setManualAddIds(prev => [...prev, adding.school_id]); setAdding(null); }} />}
    </div>
  );
}
