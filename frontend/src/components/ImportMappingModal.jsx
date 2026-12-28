import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useFocusTrap } from "../hooks/useFocusTrap";
import HourMinuteInput from "./HourMinuteInput";

// Extracted from AdminPage.jsx (was defined inline there, duplicated conceptually between
// the schools-import and users-import flows). Generic {key, label, required, hint}-driven
// column mapper with a live preview of the file's first data row — used by any bulk-import
// flow in the app that needs to map arbitrary Excel columns onto known field keys.

// Custom searchable column picker (replaces a native <select>): a free-text search box to
// narrow the list, and each option laid out as two bordered columns — the file's column
// header on one side, its sample value on the other — so long lists are quick to scan.
// `usedBy` (optional): Map column index → [{key, rank, label}] of the fields already using it —
// shown as "בשימוש: עיר" (allowed anyway); `self` = {key, rank} of this picker. `compact` = the
// small style of the wide school-import layout; `ariaLabel` names the button.
function ColumnSelect({ headers, previewRow, value, required, error, placeholder, onChange, usedBy, self, compact = false, ariaLabel, fixedLabel }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [pos, setPos] = useState(null);
  const btnRef = useRef(null);
  const popRef = useRef(null);
  const searchRef = useRef(null);

  const noneLabel = placeholder ?? (required ? "— בחר עמודה —" : "— לא ממפה —");
  const usedElsewhere = (idx) => (usedBy?.get(idx) || []).filter(u => !(self && u.key === self.key && u.rank === (self.rank ?? 0)));
  const options = useMemo(
    () => headers.map((h, i) => ({
      idx: i,
      header: h || `עמודה ${i + 1}`,
      sample: previewRow[i] != null && previewRow[i] !== "" ? String(previewRow[i]).slice(0, 60) : "",
    })),
    [headers, previewRow],
  );
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(o => o.header.toLowerCase().includes(q) || o.sample.toLowerCase().includes(q));
  }, [options, query]);

  const selected = value === null || value === undefined ? null : options[value];

  useEffect(() => {
    if (!open) return;
    const rect = btnRef.current?.getBoundingClientRect();
    if (rect) {
      const MARGIN = 12;
      const spaceBelow = window.innerHeight - rect.bottom - MARGIN;
      const spaceAbove = rect.top - MARGIN;
      // Open upward when there isn't room below (rows near the bottom of the modal) and there's
      // more room above — so the options are always visible.
      const openUp = spaceBelow < 240 && spaceAbove > spaceBelow;
      const avail = Math.max(160, (openUp ? spaceAbove : spaceBelow));
      setPos({
        openUp,
        left: rect.left,
        width: rect.width,
        top: openUp ? undefined : rect.bottom + 4,
        bottom: openUp ? window.innerHeight - rect.top + 4 : undefined,
        maxH: Math.min(320, avail),
      });
    }
    setQuery("");
    const t = setTimeout(() => searchRef.current?.focus(), 0);
    return () => clearTimeout(t);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onDown(e) {
      if (btnRef.current?.contains(e.target) || popRef.current?.contains(e.target)) return;
      setOpen(false);
    }
    function onKey(e) { if (e.key === "Escape") setOpen(false); }
    function onScroll(e) {
      // Don't close when the scroll happens inside the popover's own list.
      if (popRef.current && (e.target === popRef.current || popRef.current.contains(e.target))) return;
      setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    document.addEventListener("scroll", onScroll, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("scroll", onScroll, true);
    };
  }, [open]);

  function pick(idx) {
    onChange(idx);
    setOpen(false);
  }

  return (
    <>
      <button
        type="button"
        ref={btnRef}
        onClick={() => setOpen(o => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        className={compact
          ? `w-full min-w-0 text-xs text-right flex items-center justify-between gap-1.5 rounded-lg border px-2 py-1.5 bg-white hover:border-blue-300 ${error ? "border-red-400" : selected ? "border-emerald-300" : "border-slate-200"}`
          : `input-field text-sm text-right flex items-center justify-between gap-2 ${error ? "border-red-400" : ""}`}
      >
        <span className={`truncate ${selected ? "text-slate-800" : "text-slate-400"}`}>
          {selected ? selected.header : (fixedLabel || noneLabel)}
          {selected?.sample ? <span className="text-slate-400 text-xs"> ({selected.sample})</span> : null}
        </span>
        <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"
          className="flex-shrink-0 text-slate-400">
          <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {open && pos && createPortal(
        <div
          ref={popRef}
          dir="rtl"
          // Esc closes only this list — React bubbles it to the dialog, which would close too.
          onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } }}
          className="fixed z-[80] bg-white border border-slate-200 rounded-xl shadow-xl overflow-hidden flex flex-col"
          style={{
            top: pos.top, bottom: pos.bottom, left: pos.left,
            width: Math.max(pos.width, 320), maxWidth: "calc(100vw - 24px)",
            maxHeight: pos.maxH,
          }}
        >
          <div className="p-2 border-b border-slate-100 flex-shrink-0">
            <input
              ref={searchRef}
              type="text"
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder="חיפוש עמודה..."
              aria-label="חיפוש עמודה"
              className="w-full text-sm border border-slate-200 rounded-lg px-3 py-1.5 outline-none focus:border-blue-400"
            />
          </div>
          <div className="grid grid-cols-2 bg-slate-50 border-b border-slate-100 text-[10px] font-semibold text-slate-400 uppercase tracking-wide flex-shrink-0">
            <span className="px-3 py-1.5 text-right border-l border-slate-100">כותרת בקובץ</span>
            <span className="px-3 py-1.5 text-right">ערך לדוגמה</span>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-slate-100" role="listbox">
            <button
              type="button"
              role="option"
              aria-selected={selected === null}
              onClick={() => pick(null)}
              className={`w-full text-right px-3 py-2 text-sm hover:bg-slate-50 ${selected === null ? "bg-blue-50 text-blue-700" : "text-slate-500"}`}
            >
              {noneLabel}
            </button>
            {filtered.length === 0 ? (
              <p className="px-3 py-3 text-xs text-slate-400 text-center">לא נמצאו עמודות תואמות</p>
            ) : (
              filtered.map(o => (
                <button
                  type="button"
                  key={o.idx}
                  role="option"
                  aria-selected={value === o.idx}
                  onClick={() => pick(o.idx)}
                  className={`w-full grid grid-cols-2 hover:bg-blue-50/60 ${value === o.idx ? "bg-blue-50" : ""}`}
                >
                  <span className={`px-3 py-2 text-sm text-right truncate border-l border-slate-100 ${value === o.idx ? "text-blue-700 font-medium" : "text-slate-800"}`}>
                    {o.header}
                    {usedElsewhere(o.idx).length > 0 && (
                      <span className="block text-[10px] text-amber-700 font-normal truncate">בשימוש: {usedElsewhere(o.idx).map(u => u.label).join(", ")}</span>
                    )}
                  </span>
                  <span className="px-3 py-2 text-xs text-right truncate text-slate-500">
                    {o.sample || "—"}
                  </span>
                </button>
              ))
            )}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}

function FieldMappingRow({ label, hint, required, ranked, headers, previewRow, value, error, onChange }) {
  return (
    <div className="flex items-start gap-3">
      <div className="w-44 flex-shrink-0 text-right pt-2">
        <span className="text-sm text-slate-700">{label}</span>
        {required && <span className="text-red-500 mr-1 text-xs">*</span>}
        {hint && <p className="text-[10px] text-slate-400 mt-0.5 leading-tight">{hint}</p>}
      </div>
      <div className="flex-1">
        {ranked ? (
          <div className="flex flex-col gap-1.5">
            {Array.from({ length: ranked }).map((_, r) => (
              <div key={r} className="flex items-center gap-2">
                <span className="text-[10px] text-slate-400 w-14 flex-shrink-0">עדיפות {r + 1}</span>
                <div className="flex-1">
                  <ColumnSelect
                    headers={headers} previewRow={previewRow}
                    value={Array.isArray(value) ? value[r] : null}
                    required={required && r === 0}
                    error={error && r === 0}
                    placeholder={r === 0 ? "— בחר עמודה —" : "— ללא —"}
                    onChange={v => onChange(r, v)}
                  />
                </div>
              </div>
            ))}
          </div>
        ) : (
          <ColumnSelect
            headers={headers} previewRow={previewRow} value={value} required={required} error={error}
            onChange={v => onChange(v)}
          />
        )}
        {error && <span className="text-xs text-red-500 block mt-0.5" role="alert">נדרש מיפוי</span>}
      </div>
    </div>
  );
}

// ── "ערך קבוע לכל בתי הספר" (school import) ─────────────────────────────────────────────
// A field with `fixed: {kind, options}` gets a "+" next to its picker: one value for every school
// in the file — or, when a column is mapped too, only for the rows whose cell is empty.
function formatFixed(field, value, users) {
  if (value === undefined || value === null) return "";
  const kind = field.fixed?.kind;
  if (kind === "select" || kind === "role") return field.fixed.options.find(o => o.value === value)?.label || String(value);
  if (kind === "duration") return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
  if (kind === "users" || (kind === "access" && Array.isArray(value))) {
    return (value || []).map(id => { const u = users.find(x => x.id === id); return u ? (u.full_name || u.email) : "?"; }).join(", ");
  }
  if (kind === "access") return value === "all" ? "כולם" : "היועצים המלווים";
  return String(value);
}

function FixedValueControl({ field, value, users, hasColumn, onChange }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(value);
  const [userQuery, setUserQuery] = useState("");
  const [pos, setPos] = useState(null);
  const btnRef = useRef(null);
  const popRef = useRef(null);
  const set = value !== undefined && value !== null && !(Array.isArray(value) && value.length === 0);
  const titleId = `fixed-title-${field.key}`;

  useEffect(() => {
    if (!open) return undefined;
    setDraft(value);
    setUserQuery("");
    const rect = btnRef.current?.getBoundingClientRect();
    if (rect) {
      const left = Math.max(8, Math.min(rect.left - 220, window.innerWidth - 300));
      setPos(window.innerHeight - rect.bottom > 300
        ? { top: rect.bottom + 4, left }
        : { bottom: window.innerHeight - rect.top + 4, left });
    }
    function onDown(e) {
      if (btnRef.current?.contains(e.target) || popRef.current?.contains(e.target)) return;
      setOpen(false);
    }
    // Scrolling the window would leave the panel behind its field — close it, like the column list.
    function onScroll(e) {
      if (popRef.current && (e.target === popRef.current || popRef.current.contains(e.target))) return;
      setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("scroll", onScroll, true);
    const t = setTimeout(() => popRef.current?.querySelector("select, input, button")?.focus(), 0);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("scroll", onScroll, true);
      clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const shown = formatFixed(field, value, users);
  const kind = field.fixed.kind;
  const draftEmpty = draft === undefined || draft === null || draft === "" || (Array.isArray(draft) && draft.length === 0);

  function close() { setOpen(false); btnRef.current?.focus(); }
  function apply() { onChange(draftEmpty ? undefined : draft); close(); }
  function remove() { onChange(undefined); close(); }

  return (
    <>
      {set ? (
        <button type="button" ref={btnRef} onClick={() => setOpen(o => !o)}
          title={hasColumn ? `בתאים ריקים: ${shown}` : `לכל בתי הספר: ${shown}`}
          className="shrink-0 max-w-[11rem] truncate text-[11px] rounded-full border border-violet-200 bg-violet-50 text-violet-800 px-2 py-0.5 hover:bg-violet-100">
          {hasColumn ? "בתאים ריקים: " : "לכל בתי הספר: "}{shown}
        </button>
      ) : (
        <button type="button" ref={btnRef} onClick={() => setOpen(o => !o)}
          aria-label={`ערך קבוע לכל בתי הספר — ${field.label}`} title="ערך קבוע לכל בתי הספר"
          className="shrink-0 w-6 h-6 rounded-full border border-slate-200 text-slate-400 hover:text-violet-700 hover:border-violet-300 hover:bg-violet-50 text-sm leading-none">
          +
        </button>
      )}
      {open && pos && createPortal(
        <div ref={popRef} role="dialog" aria-modal="false" aria-labelledby={titleId} dir="rtl"
          onKeyDown={e => {
            if (e.key === "Escape") { e.stopPropagation(); close(); }
            if (e.key === "Tab") e.stopPropagation(); // the import dialog's focus trap must not pull focus out
          }}
          className="fixed z-[85] w-72 bg-white border border-slate-200 rounded-xl shadow-xl p-3 space-y-2"
          style={{ top: pos.top, bottom: pos.bottom, left: pos.left }}>
          <p id={titleId} className="text-sm font-semibold text-slate-800">ערך קבוע — {field.label}</p>
          <p className="text-xs text-slate-500">
            ערך זה ייכנס לכל בתי הספר בקובץ. אם בחרתם גם עמודה — הוא ייכנס רק בשורות שהתא בהן ריק.
          </p>
          {(kind === "select" || kind === "role") && (
            <>
              <label htmlFor={`fixed-${field.key}`} className="sr-only">{field.label}</label>
              <select id={`fixed-${field.key}`} value={draft ?? ""} onChange={e => setDraft(e.target.value || undefined)}
                className="w-full text-sm border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
                <option value="">בחר...</option>
                {field.fixed.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </>
          )}
          {kind === "number" && (
            <>
              <label htmlFor={`fixed-${field.key}`} className="sr-only">{field.label}</label>
              <input id={`fixed-${field.key}`} type="number" min="0" inputMode="numeric" value={draft ?? ""}
                onChange={e => setDraft(e.target.value === "" ? undefined : Math.max(0, parseInt(e.target.value, 10) || 0))}
                className="w-28 text-sm border border-slate-300 rounded-lg px-2 py-1.5" />
            </>
          )}
          {kind === "duration" && (
            <HourMinuteInput idPrefix={`fixed-${field.key}`} label={field.label} minutes={draft ?? null}
              onChange={v => setDraft(v == null ? undefined : v)} />
          )}
          {kind === "access" && (
            // "גישה": everyone / the school's accompanying advisors / chosen users (draft = "all" | "advisors" | [ids]).
            <fieldset className="space-y-1">
              <legend className="sr-only">{field.label}</legend>
              {[["all", "כולם"], ["advisors", "היועצים המלווים של כל בית ספר"], ["users", "משתמשים מסוימים"]].map(([v, label]) => (
                <label key={v} className="flex items-center gap-2 text-sm cursor-pointer">
                  <input type="radio" name={`fixed-${field.key}-mode`} className="accent-violet-600"
                    checked={v === "users" ? Array.isArray(draft) : draft === v}
                    onChange={() => setDraft(v === "users" ? [] : v)} />
                  {label}
                </label>
              ))}
            </fieldset>
          )}
          {(kind === "users" || (kind === "access" && Array.isArray(draft))) && (
            <div className="space-y-1.5">
              <label htmlFor={`fixed-${field.key}-q`} className="sr-only">חיפוש משתמש</label>
              <input id={`fixed-${field.key}-q`} type="text" value={userQuery} onChange={e => setUserQuery(e.target.value)}
                placeholder="חיפוש משתמש..." className="w-full text-sm border border-slate-300 rounded-lg px-2 py-1.5" />
              <div className="max-h-44 overflow-y-auto border border-slate-100 rounded-lg divide-y divide-slate-50">
                {users.filter(u => !userQuery.trim() || `${u.full_name || ""} ${u.email || ""}`.includes(userQuery.trim())).map(u => {
                  const on = (draft || []).includes(u.id);
                  return (
                    <label key={u.id} className="flex items-center gap-2 px-2 py-1.5 text-sm cursor-pointer hover:bg-slate-50">
                      <input type="checkbox" checked={on} className="accent-violet-600"
                        onChange={() => setDraft(on ? (draft || []).filter(x => x !== u.id) : [...(draft || []), u.id])} />
                      {u.full_name || u.email}
                    </label>
                  );
                })}
                {users.length === 0 && <p className="px-2 py-2 text-xs text-slate-400">אין משתמשים להצגה</p>}
              </div>
              <p className="text-[11px] text-slate-500">{kind === "access" ? "אפשר לבחור כמה משתמשים." : "אפשר לבחור יותר מיועץ אחד."}</p>
            </div>
          )}
          <div className="flex items-center gap-2 pt-1">
            <button type="button" onClick={apply} disabled={draftEmpty && !set}
              className="text-xs px-3 py-1.5 rounded-lg font-medium bg-violet-600 text-white hover:bg-violet-700 disabled:opacity-40">אישור</button>
            {set && <button type="button" onClick={remove} className="text-xs px-3 py-1.5 rounded-lg font-medium text-red-600 hover:bg-red-50">הסר</button>}
            <button type="button" onClick={close}
              className="text-xs px-3 py-1.5 rounded-lg font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}

// "?" next to a section's title (`section.help` = {title, lines}) → a small explanation window.
function SectionHelp({ help, sectionId }) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef(null);
  const close = () => { setOpen(false); setTimeout(() => btnRef.current?.focus(), 0); };
  return (
    <>
      <button type="button" ref={btnRef} onClick={() => setOpen(true)} aria-label={help.title}
        className="inline-flex items-center gap-1 text-xs font-normal text-blue-600 hover:text-blue-800">
        <span aria-hidden="true" className="inline-flex items-center justify-center w-4 h-4 rounded-full border border-blue-300 text-[10px]">?</span>
        איך זה עובד?
      </button>
      {open && createPortal(<SectionHelpDialog help={help} id={`imp-help-${sectionId}`} onClose={close} />, document.body)}
    </>
  );
}

function SectionHelpDialog({ help, id, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[90] flex items-center justify-center bg-black/30 p-4" dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={`${id}-title`}
        // Keys stay here — React bubbles them to the import window, whose Esc would close it too.
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-lg p-5 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h3 id={`${id}-title`} className="font-bold text-slate-900">{help.title}</h3>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>
        <div className="text-sm text-slate-700 space-y-2 leading-relaxed">
          {help.lines.map((line, i) => <p key={i}>{line}</p>)}
        </div>
        <div className="pt-1">
          <button type="button" onClick={onClose} className="btn-blue text-sm px-4 py-1.5">הבנתי</button>
        </div>
      </div>
    </div>
  );
}

function HintIcon({ hint }) {
  if (!hint) return null;
  return (
    <span role="img" aria-label={`הסבר: ${hint}`} title={hint} tabIndex={0}
      className="shrink-0 inline-flex items-center justify-center w-4 h-4 rounded-full border border-slate-300 text-[10px] text-slate-400 cursor-help select-none">?</span>
  );
}

// `directoryFill` (school import only): shows the "השלם את שאר הפרטים מהמאגר" checkbox; while it is
// checked, a field marked `requiredUnlessFill` is optional (the directory supplies it).
// `onBack` (optional): a "חזרה" button; `initialMapping` / `initialFill` / `initialFixed` restore an earlier mapping.
// Fields sharing `requiredOneOf` (label: `requiredOneOfLabel`) = at least one of them must be mapped.
// `layout` (school import): the wide window — sections of fields (`field.section`), some as small
// tables (`field.table` / `row` / `col`); `fixedUsers` = the users a fixed "יועץ מלווה" is picked from.
// onConfirm(mapping, {fillFromDirectory, fixed}).
export function ImportMappingModal({ headers, previewRow, totalRows, fieldConfig, confirmLabel, onConfirm, onCancel, error, directoryFill = false, onBack, initialMapping, initialFill = false, initialFixed, layout, fixedUsers = [] }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const [mapping, setMapping] = useState(() => initialMapping ||
    Object.fromEntries(fieldConfig.map(f => [f.key, f.ranked ? Array(f.ranked).fill(null) : null]))
  );
  const [fixed, setFixed] = useState(() => initialFixed || {});
  const [tried, setTried] = useState(false);
  const [fillFromDirectory, setFillFromDirectory] = useState(initialFill);
  const [openTables, setOpenTables] = useState({});

  const hasColumn = (f) => (f.ranked
    ? (mapping[f.key] || []).some(c => c !== null && c !== undefined)
    : mapping[f.key] !== null && mapping[f.key] !== undefined);
  const hasFixed = (f) => fixed[f.key] !== undefined && !(Array.isArray(fixed[f.key]) && fixed[f.key].length === 0);
  const isUnmapped = (f) => !hasColumn(f) && !hasFixed(f);
  const isRequired = (f) => f.required && !(fillFromDirectory && f.requiredUnlessFill);
  const oneOfGroups = [...new Set(fieldConfig.filter(f => f.requiredOneOf).map(f => f.requiredOneOf))].map(key => ({
    key, fields: fieldConfig.filter(f => f.requiredOneOf === key),
    label: fieldConfig.find(f => f.requiredOneOf === key).requiredOneOfLabel,
  }));
  const groupUnmapped = (g) => g.fields.every(f => isUnmapped(f));
  const missingRequired = fieldConfig.some(f => isRequired(f) && isUnmapped(f)) || oneOfGroups.some(groupUnmapped);

  // Which fields use each file column ("בשימוש" in the picker, "עמודות שלא שויכו" below).
  const usedBy = useMemo(() => {
    const m = new Map();
    for (const f of fieldConfig) {
      const cols = f.ranked ? (mapping[f.key] || []) : [mapping[f.key]];
      cols.forEach((c, r) => {
        if (c === null || c === undefined) return;
        if (!m.has(c)) m.set(c, []);
        m.get(c).push({ key: f.key, rank: r, label: f.ranked ? `${f.label} (עדיפות ${r + 1})` : f.label });
      });
    }
    return m;
  }, [mapping, fieldConfig]);

  function setRanked(key, rankIdx, colIdx) {
    setMapping(p => {
      const arr = Array.isArray(p[key]) ? [...p[key]] : [];
      arr[rankIdx] = colIdx;
      return { ...p, [key]: arr };
    });
  }

  function handleConfirm() {
    setTried(true);
    if (missingRequired) return;
    const cleanFixed = Object.fromEntries(Object.entries(fixed).filter(([, v]) => v !== undefined));
    onConfirm(mapping, { fillFromDirectory: directoryFill && fillFromDirectory, fixed: cleanFixed });
  }

  const fillCheckbox = directoryFill ? (
    <div className="rounded-xl border border-blue-200 bg-blue-50/60 px-3 py-2">
      <label htmlFor="import-fill-from-directory" className="flex items-start gap-2 cursor-pointer">
        <input id="import-fill-from-directory" type="checkbox" checked={fillFromDirectory}
          onChange={e => setFillFromDirectory(e.target.checked)} className="mt-0.5 accent-blue-600" />
        <span className="text-sm text-slate-700">
          <b>השלם את שאר הפרטים מהמאגר</b>
          <span className="block text-xs text-slate-500 mt-0.5">
            מילוי פרטים טכניים באופן אוטומטי ממאגר בתי הספר הרשמי של משרד החינוך (שם מוסד, עיר, כתובת, טלפון בית הספר, שם המנהל, מחוז, בעלות ועוד).
          </span>
        </span>
      </label>
    </div>
  ) : null;

  const footer = (
    <div className="px-6 py-3 border-t border-slate-100 flex-shrink-0">
      {error && <p role="alert" className="text-sm text-red-600 mb-2">{error}</p>}
      <div className="flex items-center gap-3 flex-wrap">
        <button onClick={handleConfirm} className="btn-blue text-sm px-5 py-2">
          {confirmLabel}
        </button>
        {onBack && <button type="button" onClick={onBack} className="btn-ghost text-sm px-5 py-2">→ חזרה</button>}
        <button onClick={onCancel} className="btn-ghost text-sm px-5 py-2">ביטול</button>
        {layout && tried && missingRequired && (
          <span role="alert" className="text-xs text-red-600">יש שדות חובה שעוד לא מופו (מסומנים באדום)</span>
        )}
      </div>
    </div>
  );

  // ── The wide school-import window ──
  if (layout) {
    const requiredFields = fieldConfig.filter(isRequired);
    const requiredTotal = requiredFields.length + oneOfGroups.length;
    const requiredDone = requiredFields.filter(f => !isUnmapped(f)).length + oneOfGroups.filter(g => !groupUnmapped(g)).length;
    const mappedCount = fieldConfig.filter(f => !isUnmapped(f)).length;
    const groupOf = (f) => oneOfGroups.find(g => g.key === f.requiredOneOf);
    const fieldError = (f) => tried && ((isRequired(f) && isUnmapped(f)) || (!!groupOf(f) && groupUnmapped(groupOf(f))));

    const picker = (f, rank = 0) => (
      <ColumnSelect
        compact headers={headers} previewRow={previewRow} usedBy={usedBy} self={{ key: f.key, rank }}
        ariaLabel={f.ranked ? `${f.label} — עדיפות ${rank + 1}` : f.label}
        value={f.ranked ? (mapping[f.key]?.[rank] ?? null) : mapping[f.key]}
        error={rank === 0 && fieldError(f)}
        placeholder={f.ranked && rank > 0 ? "— ללא —" : undefined}
        fixedLabel={hasFixed(f) && !hasColumn(f) && rank === 0 ? "— לפי הערך הקבוע —" : undefined}
        onChange={v => (f.ranked ? setRanked(f.key, rank, v) : setMapping(p => ({ ...p, [f.key]: v })))}
      />
    );
    const fixedControl = (f) => (f.fixed ? (
      <FixedValueControl field={f} value={fixed[f.key]} users={fixedUsers} hasColumn={hasColumn(f)}
        onChange={v => setFixed(p => ({ ...p, [f.key]: v }))} />
    ) : null);
    const tags = (f) => (
      <>
        {!isUnmapped(f) && <span role="img" aria-label="מופה" className="text-emerald-600 text-xs">✓</span>}
        {fillFromDirectory && f.fromDirectory && (
          <span className="text-[10px] rounded-full bg-blue-50 text-blue-700 border border-blue-200 px-1.5 whitespace-nowrap"
            title="אם אין ערך בקובץ — יילקח ממאגר בתי הספר">יושלם מהמאגר</span>
        )}
      </>
    );

    const fieldRow = (f) => (
      <div key={f.key} className="flex items-center gap-2 min-w-0">
        <div className="w-32 shrink-0 flex items-center gap-1 text-xs text-slate-700">
          <span className="truncate" title={f.label}>{f.label}</span>
          {isRequired(f) && <span className="text-red-500">*</span>}
          <HintIcon hint={f.hint} />
        </div>
        <div className="flex-1 min-w-0">{picker(f)}</div>
        {fixedControl(f)}
        {tags(f)}
      </div>
    );

    const noteLines = (note) => (note ? (
      <div className="text-[11px] text-slate-500 mb-1.5 space-y-0.5">
        {(Array.isArray(note) ? note : [note]).map((line, i) => <p key={i}>{line}</p>)}
      </div>
    ) : null);

    const renderTable = (t, fields) => {
      const mappedCount = fields.filter(f => !isUnmapped(f)).length;
      // A collapsible table starts open only when something in it is already mapped; the user may
      // open / close it at any time (its mappings are kept while closed).
      const isOpen = !t.collapsible || (openTables[t.id] ?? mappedCount > 0);
      if (!isOpen) {
        return (
          <div>
            <button type="button" aria-expanded="false" onClick={() => setOpenTables(p => ({ ...p, [t.id]: true }))}
              className="text-xs text-blue-600 hover:underline">
              + {t.collapsible}{mappedCount > 0 ? ` (${mappedCount} שדות מופו)` : ""}
            </button>
            {noteLines(t.note)}
          </div>
        );
      }
      const cell = (row, col) => fields.find(f => f.row === row.id && f.col === col.id);
      return (
        <div>
          {t.collapsible && (
            <button type="button" aria-expanded="true" onClick={() => setOpenTables(p => ({ ...p, [t.id]: false }))}
              className="text-xs font-semibold text-slate-600 hover:text-blue-700 mb-1">
              − {t.collapsible}
            </button>
          )}
          {noteLines(t.note)}
          <table className="w-full text-xs table-fixed">
            <thead>
              <tr>
                <th scope="col" className="w-28 text-right font-medium text-slate-500 pb-1"><span className="sr-only">{t.rowHeader || "שורה"}</span></th>
                {t.ranked
                  ? Array.from({ length: t.ranked }).map((_, r) => <th key={r} scope="col" className="text-right font-medium text-slate-500 pb-1 px-1">עדיפות {r + 1}</th>)
                  : t.cols.map(c => <th key={c.id} scope="col" className="text-right font-medium text-slate-500 pb-1 px-1">{c.label}</th>)}
                {t.ranked && <th scope="col" className="w-24 pb-1 text-right font-medium text-slate-500 px-1">ערך קבוע</th>}
              </tr>
            </thead>
            <tbody>
              {t.ranked
                ? fields.map(f => (
                  <tr key={f.key}>
                    <th scope="row" className="text-right font-normal text-slate-700 py-1 pl-1">
                      <span className="flex items-center gap-1 min-w-0">
                        <span className="truncate" title={f.label}>{f.rowLabel || f.label}</span>
                        <HintIcon hint={f.hint} />
                        {!isUnmapped(f) && <span role="img" aria-label="מופה" className="text-emerald-600">✓</span>}
                      </span>
                    </th>
                    {Array.from({ length: t.ranked }).map((_, r) => <td key={r} className="py-1 px-1">{picker(f, r)}</td>)}
                    <td className="py-1 px-1">{fixedControl(f)}</td>
                  </tr>
                ))
                : t.rows.map(row => (
                  <tr key={row.id}>
                    <th scope="row" className="text-right font-normal text-slate-700 py-1 pl-1">{row.label}</th>
                    {t.cols.map(col => {
                      const f = cell(row, col);
                      return (
                        <td key={col.id} className="py-1 px-1">
                          {f ? (
                            <div className="flex items-center gap-1 min-w-0">
                              <div className="flex-1 min-w-0">{picker(f)}</div>
                              {fixedControl(f)}
                              {tags(f)}
                            </div>
                          ) : null}
                        </td>
                      );
                    })}
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      );
    };

    const renderSection = (sec) => {
      const secFields = fieldConfig.filter(f => f.section === sec.id);
      const loose = secFields.filter(f => !f.table);
      return (
        <section key={sec.id} aria-labelledby={`imp-sec-${sec.id}`} className="bg-white rounded-xl border border-black p-4">
          <div className="flex items-center gap-3 mb-3">
            <h3 id={`imp-sec-${sec.id}`} className="text-sm font-bold text-slate-800">{sec.title}</h3>
            {sec.help && <SectionHelp help={sec.help} sectionId={sec.id} />}
          </div>
          {loose.length > 0 && (
            <div className={`grid gap-x-6 gap-y-2 ${sec.columns === 2 ? "grid-cols-1 md:grid-cols-2" : "grid-cols-1"}`}>
              {loose.map(fieldRow)}
            </div>
          )}
          {(sec.tables || []).map(t => (
            <div key={t.id} className={loose.length || t.collapsible ? "mt-3" : ""}>
              {renderTable(t, secFields.filter(f => f.table === t.id))}
              {t.requiredOneOf && tried && oneOfGroups.some(g => g.key === t.requiredOneOf && groupUnmapped(g)) && (
                <p role="alert" className="text-xs text-red-500 mt-1">יש לבחור עמודה (או ערך קבוע) ליועץ מלווה אחד לפחות</p>
              )}
            </div>
          ))}
        </section>
      );
    };
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center p-3"
        style={{ background: "rgba(15,23,42,0.55)" }}
        onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
        <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="import-modal-title" onKeyDown={handleKeyDown} dir="rtl"
          className="bg-slate-50 rounded-2xl shadow-2xl flex flex-col" style={{ width: "95vw", height: "90vh" }}>
          <div className="px-6 pt-4 pb-3 border-b border-slate-200 bg-white rounded-t-2xl flex-shrink-0 flex items-start gap-4 flex-wrap">
            <div className="min-w-0">
              <h2 id="import-modal-title" className="font-bold text-slate-900 text-lg">מיפוי עמודות לייבוא</h2>
              <p className="text-sm text-slate-500 mt-0.5">
                נמצאו <strong>{totalRows}</strong> שורות · בחרו לכל שדה את העמודה המתאימה בקובץ, או ערך קבוע לכל בתי הספר (+)
              </p>
              <p className="text-xs mt-1" role="status">
                <span className={requiredDone === requiredTotal ? "text-emerald-700" : "text-amber-700"}>שדות חובה: {requiredDone}/{requiredTotal}</span>
                <span className="text-slate-400"> · </span>
                <span className="text-slate-600">מופו {mappedCount} שדות</span>
              </p>
            </div>
            {fillCheckbox && <div className="flex-1 min-w-[18rem] max-w-xl mr-auto">{fillCheckbox}</div>}
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto px-5 py-4">
            {/* Two columns on a wide screen: the wide one (`column: "main"`) and the narrow one ("side"). */}
            <div className="grid grid-cols-1 xl:grid-cols-3 gap-4 items-start">
              <div className="xl:col-span-2 flex flex-col gap-4">{layout.filter(sec => sec.column !== "side").map(renderSection)}</div>
              <div className="flex flex-col gap-4">{layout.filter(sec => sec.column === "side").map(renderSection)}</div>
            </div>
          </div>

          <div className="bg-white rounded-b-2xl">{footer}</div>
        </div>
      </div>
    );
  }

  // ── The compact list (user import) ──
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
        aria-labelledby="import-modal-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl w-full flex flex-col"
        style={{ maxWidth: 640, maxHeight: "88vh" }}
      >
        <div className="px-6 pt-5 pb-3 border-b border-slate-100 flex-shrink-0">
          <h2 id="import-modal-title" className="font-bold text-slate-900 text-lg">מיפוי עמודות לייבוא</h2>
          <p className="text-sm text-slate-500 mt-0.5">
            נמצאו <strong>{totalRows}</strong> שורות · התאם כל שדה לעמודה המתאימה בקובץ
          </p>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-4">
          {fillCheckbox && <div className="mb-5">{fillCheckbox}</div>}
          <p className="text-[11px] font-semibold text-slate-400 uppercase tracking-wide mb-3">שדות חובה</p>
          <div className="flex flex-col gap-3 mb-6">
            {fieldConfig.filter(f => isRequired(f)).map(f => (
              <FieldMappingRow
                key={f.key}
                label={f.label}
                hint={f.hint}
                required
                ranked={f.ranked}
                headers={headers}
                previewRow={previewRow}
                value={mapping[f.key]}
                error={tried && isUnmapped(f)}
                onChange={f.ranked
                  ? (rankIdx, v) => setRanked(f.key, rankIdx, v)
                  : v => setMapping(p => ({ ...p, [f.key]: v }))}
              />
            ))}
          </div>
          {oneOfGroups.map(g => (
            <div key={g.key} className="mb-6">
              <p className="text-xs text-slate-600 mb-2">
                <b>{g.label}</b> — יש לבחור עמודה לפחות לאחד מהם (רק לסוגים שיש בקובץ)<span className="text-red-500 mr-1">*</span>
              </p>
              <div className="flex flex-col gap-3">
                {g.fields.map(f => (
                  <FieldMappingRow
                    key={f.key}
                    label={f.label}
                    hint={f.hint}
                    ranked={f.ranked}
                    headers={headers}
                    previewRow={previewRow}
                    value={mapping[f.key]}
                    onChange={v => setMapping(p => ({ ...p, [f.key]: v }))}
                  />
                ))}
              </div>
              {tried && groupUnmapped(g) && (
                <span className="text-xs text-red-500 block mt-1" role="alert">יש לבחור עמודה לפחות לאחד מהם</span>
              )}
            </div>
          ))}
          <div className="h-px bg-slate-100 mb-5" />
          <p className="text-[11px] font-semibold text-slate-400 uppercase tracking-wide mb-3">שדות אופציונליים</p>
          <div className="flex flex-col gap-3">
            {fieldConfig.filter(f => !isRequired(f) && !f.requiredOneOf).map(f => (
              <FieldMappingRow
                key={f.key}
                label={f.label}
                hint={f.hint}
                ranked={f.ranked}
                headers={headers}
                previewRow={previewRow}
                value={mapping[f.key]}
                onChange={f.ranked
                  ? (rankIdx, v) => setRanked(f.key, rankIdx, v)
                  : v => setMapping(p => ({ ...p, [f.key]: v }))}
              />
            ))}
          </div>
        </div>

        {footer}
      </div>
    </div>
  );
}

export default ImportMappingModal;
