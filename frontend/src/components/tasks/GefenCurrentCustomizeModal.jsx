import { memo, useCallback, useMemo, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { useRowVirtualizer } from "../../hooks/useRowVirtualizer";
import { VirtualRows } from "../common/VirtualRows";

// "התאמה אישית" for גפן+שוטף schools in a round — one meeting or two, per school. Works like
// StageScopeCustomizeModal (the six-year window): `overrides` holds exceptions only; a row without
// one shows its default (defaultOf — the outside button, or the card's "נקבעות בנפרד") and keeps
// following it. Everything stays in a local draft until "אישור". columns = extra columns
// [{key, label, render(school)}]; warnOf(school) = a warning under its name (e.g. different
// meeting coordinators).

const getSchoolKey = s => s.school_id;

const SchoolRow = memo(function SchoolRow({ school, columns, options, value, isCustom, warning, note, onChoose }) {
  return (
    <tr className={`border-b border-slate-100 ${isCustom ? "bg-blue-50/60" : warning ? "bg-amber-50/60" : ""}`}>
      <td className="px-4 py-2 text-sm text-slate-800">
        <span>{school.school_name}</span>
        {note && <span className="block text-[11px] text-slate-600">{note}</span>}
        {warning && <span className="block text-[11px] text-amber-800">⚠ {warning}</span>}
      </td>
      <td className="px-3 py-2 text-sm text-slate-600 whitespace-nowrap">{school.symbol || "—"}</td>
      {columns.map(c => <td key={c.key} className="px-3 py-2 text-sm text-slate-700">{c.render(school) || "—"}</td>)}
      <td className="px-3 py-2">
        <div role="group" aria-label={`בחירה עבור ${school.school_name}`} className="flex flex-wrap gap-1.5">
          {options.map(opt => (
            <button key={opt.value} type="button" aria-pressed={value === opt.value} onClick={() => onChoose(school, opt.value)}
              className={`text-xs px-2.5 py-1 rounded-lg border whitespace-nowrap transition-colors ${
                value === opt.value ? "bg-blue-600 border-blue-600 text-white font-semibold" : "border-slate-400 text-black hover:bg-slate-50"}`}>
              {opt.label}
            </button>
          ))}
        </div>
      </td>
    </tr>
  );
});

export default function GefenCurrentCustomizeModal({ title, explain, schools, options, columns = [], defaultOf, noteOf, warnOf, overrides, onConfirm, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [draft, setDraft] = useState(() => ({ ...(overrides || {}) }));
  const [query, setQuery] = useState("");
  const [onlyWarned, setOnlyWarned] = useState(false);
  const warnedCount = useMemo(() => schools.filter(s => warnOf?.(s)).length, [schools, warnOf]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return schools.filter(s => (!onlyWarned || warnOf?.(s))
      && (!q || (s.school_name || "").toLowerCase().includes(q) || String(s.symbol || "").includes(q)));
  }, [schools, query, onlyWarned, warnOf]);

  const { scrollRef, virtualizer, items, padTop, padBottom } = useRowVirtualizer(filtered, { estimateSize: 50, getItemKey: getSchoolKey });

  // Choosing the row's default removes its exception; choosing it again does nothing.
  const choose = useCallback((school, value) => {
    setDraft(prev => {
      const next = { ...prev };
      if (value === defaultOf(school)) delete next[school.school_id];
      else next[school.school_id] = value;
      return next;
    });
  }, [defaultOf]);

  function applyToShown(value) {
    setDraft(prev => {
      const next = { ...prev };
      for (const s of filtered) {
        if (value === defaultOf(s)) delete next[s.school_id];
        else next[s.school_id] = value;
      }
      return next;
    });
  }

  const customCount = schools.filter(s => draft[s.school_id]).length;
  const colCount = 3 + columns.length;

  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="gc-customize-title" onKeyDown={handleKeyDown}
        className="bg-white shadow-2xl rounded-2xl w-full max-w-6xl max-h-[90vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="gc-customize-title" className="font-bold text-slate-800">התאמה אישית — {title}</h2>
          {explain && <p className="text-xs text-slate-500 mt-1">{explain}</p>}
        </div>

        <div className="px-6 py-3 flex flex-col gap-2 border-b border-slate-100">
          <div>
            <label htmlFor="gc-search" className="block text-xs font-medium text-black mb-1">חיפוש לפי שם מוסד או סמל מוסד</label>
            <input id="gc-search" type="text" value={query} onChange={e => setQuery(e.target.value)}
              className="w-full text-sm border border-slate-300 rounded-lg px-3 py-1.5 outline-none focus:border-blue-400" />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <div role="group" aria-label={`החל על כל ${filtered.length} בתי הספר המוצגים`} className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-medium text-black">החל על כל המוצגים ({filtered.length}):</span>
              {options.map(opt => (
                <button key={opt.value} type="button" disabled={filtered.length === 0} onClick={() => applyToShown(opt.value)}
                  className="text-xs px-2.5 py-1 rounded-lg bg-slate-100 text-slate-700 hover:bg-slate-200 disabled:opacity-50">{opt.label}</button>
              ))}
            </div>
            {warnedCount > 0 && (
              <label className="flex items-center gap-1.5 text-xs text-amber-900">
                <input type="checkbox" checked={onlyWarned} onChange={e => setOnlyWarned(e.target.checked)} className="accent-amber-600" />
                {warnedCount === 1 ? "להציג רק את בית הספר עם ⚠" : `להציג רק את ${warnedCount} בתי הספר עם ⚠`}
              </label>
            )}
          </div>
        </div>

        <div ref={scrollRef} className="flex-1 min-h-0 overflow-auto" style={{ maxHeight: "55vh" }}>
          <table className="w-full min-w-[960px] text-right">
            <thead className="sticky top-0 z-10 bg-slate-50">
              <tr className="text-xs text-slate-600 border-b border-slate-200">
                <th scope="col" className="px-4 py-2 font-semibold">בית ספר</th>
                <th scope="col" className="px-3 py-2 font-semibold w-24">סמל</th>
                {columns.map(c => <th key={c.key} scope="col" className="px-3 py-2 font-semibold">{c.label}</th>)}
                <th scope="col" className="px-3 py-2 font-semibold w-[340px]">איך לקבוע?</th>
              </tr>
            </thead>
            <VirtualRows items={items} padTop={padTop} padBottom={padBottom} colSpan={colCount}
              measureElement={virtualizer.measureElement} rows={filtered} rowKey={getSchoolKey}>
              {school => (
                <SchoolRow school={school} columns={columns} options={options} value={draft[school.school_id] || defaultOf(school)}
                  isCustom={!!draft[school.school_id]} warning={warnOf?.(school)} note={noteOf?.(school)} onChoose={choose} />
              )}
            </VirtualRows>
          </table>
          {filtered.length === 0 && <p role="status" className="text-sm text-slate-500 text-center py-8">לא נמצאו בתי ספר</p>}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 px-6 py-4 border-t border-slate-100">
          <div className="flex flex-wrap items-center gap-3">
            <span role="status" className="text-xs text-slate-600">{customCount} מתוך {schools.length} בתי ספר בהתאמה אישית</span>
            <button type="button" disabled={Object.keys(draft).length === 0} onClick={() => setDraft({})}
              className="text-xs font-medium text-red-600 hover:underline disabled:opacity-40 disabled:no-underline">בטל את כל ההתאמות האישיות</button>
          </div>
          <div className="flex gap-2">
            <button type="button" onClick={onCancel} className="px-4 py-2 rounded-xl text-sm font-medium text-slate-600 hover:bg-slate-100">ביטול</button>
            <button type="button" onClick={() => onConfirm(draft)} className="px-4 py-2 rounded-xl text-sm font-medium bg-blue-600 text-white hover:bg-blue-700">אישור</button>
          </div>
        </div>
      </div>
    </div>
  );
}
