import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import axios from "axios";
import Sidebar from "../components/Sidebar";
import { supabase } from "../lib/supabase";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { useRowVirtualizer } from "../hooks/useRowVirtualizer";
import { VirtualRows } from "../components/common/VirtualRows";
import {
  ColumnHeaderFilter, buildRowComparator, describeColumnFilter, passesAllColumnFilters, textMatchesQuery,
} from "../components/table/columnFilters";
import { MINISTRY_STAGE_VALUES, MINISTRY_STAGE_OTHER } from "../constants/ministryStages";
import { PROFILE_SELECT_FIELDS, profileFieldLabel } from "../constants/schoolProfileFields";
import { GRADE_ORDER } from "../constants/gradeLevels";
import { adoptDirectorySchool, DIRECTORY_TAG_LABELS, DIRECTORY_TAG_CLASSES } from "../lib/directory";
import DirectoryOrgImportModal from "../components/DirectoryOrgImportModal";
import { DISTRICT_OPTIONS } from "../constants/clientEntities";

// "מאגר בתי ספר" — the national school directory. The whole directory (~6,000 schools) is loaded
// once (GET /directory/schools-all, gzip-compressed) and filtered / sorted in the browser, like the
// home screen's school list; only the rows in view are drawn (virtualization).
const SUPERVISION_OPTIONS = ["ממלכתי", "ממלכתי דתי", "חרדי"];
const SECTOR_OPTIONS = ["יהודי", "ערבי", "בדואי", "דרוזי", "צ'רקסי"];
const STAGE_OPTIONS = MINISTRY_STAGE_VALUES.filter(v => v !== MINISTRY_STAGE_OTHER);
// Entries the (older) district file didn't cover.
const NO_DISTRICT = "__none__";
const EMPTY_FILTERS = { q: "", city: "", ministry_stage: "", district: "", supervision: "", sector: "" };

// schools.study_days codes, in week order, with the letter the school card shows.
const DAY_LABELS = [["sun", "א"], ["mon", "ב"], ["tue", "ג"], ["wed", "ד"], ["thu", "ה"], ["fri", "ו"], ["sat", "ש"]];
const DAY_LABEL = Object.fromEntries(DAY_LABELS);
const DAY_ORDER = DAY_LABELS.map(([v]) => v);

const NAME_META = { key: "name", label: "שם", fmt: "text" };
const COLUMNS = [
  { key: "symbol", label: "סמל מוסד", fmt: "text" },
  { key: "city", label: "יישוב", fmt: "text" },
  { key: "address", label: "כתובת", fmt: "text" },
  { key: "phone", label: "טלפון", fmt: "text" },
  { key: "principal_name", label: "מנהל/ת", fmt: "text" },
  { key: "ministry_stage", label: "שלב חינוך", fmt: "text" },
  { key: "district", label: "מחוז", fmt: "text" },
  { key: "supervision", label: "פיקוח", fmt: "text" },
  { key: "sector", label: "מגזר", fmt: "text" },
  { key: "education_authority", label: "רשות חינוך", fmt: "text" },
  { key: "ownership_name", label: "בעלות", fmt: "text" },
  { key: "grade_levels", label: "שכבות לימוד", fmt: "textMulti" },
  { key: "study_days", label: "ימי לימוד", fmt: "textMulti" },
  ...PROFILE_SELECT_FIELDS.map(f => ({ key: f.key, label: f.label, fmt: "text" })),
  { key: "founded_year", label: "שנת ייסוד", fmt: "int" },
  { key: "tag", label: "סטטוס בארגון", fmt: "text" },
];
const COLUMN_KEYS = COLUMNS.map(c => c.key);
const FILTER_META = [NAME_META, ...COLUMNS];
// The columns the screen always showed — the rest are opt-in through "עמודות להצגה".
const DEFAULT_VISIBLE = ["symbol", "city", "ministry_stage", "district", "principal_name", "phone", "tag"];
const PREFS_KEY = "directory"; // profiles.client_tables_prefs[PREFS_KEY] = {order, visible}

// ["א","ב","ג"] -> "א-ג" (runs of 3+ collapse), following the given order.
function compactSelection(values, order, labelOf = v => v) {
  const idx = (values || []).map(v => order.indexOf(v)).filter(i => i >= 0).sort((a, b) => a - b);
  const parts = [];
  let i = 0;
  while (i < idx.length) {
    let j = i;
    while (j + 1 < idx.length && idx[j + 1] === idx[j] + 1) j++;
    if (j - i >= 2) parts.push(`${labelOf(order[idx[i]])}-${labelOf(order[idx[j]])}`);
    else for (let k = i; k <= j; k++) parts.push(labelOf(order[idx[k]]));
    i = j + 1;
  }
  return parts.join(", ");
}

function filterValuesFor(item) {
  const grades = GRADE_ORDER.filter(g => (item.grade_levels || []).includes(g));
  const days = DAY_ORDER.filter(d => (item.study_days || []).includes(d)).map(d => DAY_LABEL[d]);
  return {
    name: item.name || null,
    symbol: item.symbol || null,
    city: item.city || null,
    address: item.address || null,
    phone: item.phone || null,
    principal_name: item.principal_name || null,
    ministry_stage: item.ministry_stage || null,
    district: item.district || null,
    supervision: item.supervision || null,
    sector: item.sector || null,
    education_authority: item.education_authority || null,
    ownership_name: item.ownership_name || null,
    grade_levels: grades,
    study_days: days,
    ...Object.fromEntries(PROFILE_SELECT_FIELDS.map(f => [f.key, profileFieldLabel(item, f.key) || null])),
    founded_year: item.founded_year ?? null,
    tag: DIRECTORY_TAG_LABELS[item.tag] || null,
  };
}

function renderCell(row, col) {
  const { data, filterValues: v } = row;
  if (col.key === "tag") return <TagBadge tag={data.tag} />;
  if (col.key === "grade_levels") return compactSelection(data.grade_levels, GRADE_ORDER) || "—";
  if (col.key === "study_days") return compactSelection(data.study_days, DAY_ORDER, d => DAY_LABEL[d]) || "—";
  if (col.key === "founded_year") return v.founded_year ? String(v.founded_year) : "—";
  if (col.key === "phone") return v.phone ? <span dir="ltr">{v.phone}</span> : "—";
  return v[col.key] || "—";
}

function TagBadge({ tag }) {
  if (!DIRECTORY_TAG_LABELS[tag]) return null;
  return (
    <span className={`inline-block text-xs font-medium px-2 py-0.5 rounded-full border ${DIRECTORY_TAG_CLASSES[tag]}`}>
      {DIRECTORY_TAG_LABELS[tag]}
    </span>
  );
}

const DirectoryRow = memo(function DirectoryRow({ row, visibleCols, onOpen }) {
  return (
    <tr className="group border-b border-slate-100 hover:bg-blue-50/40">
      <td className="px-4 py-2.5 border-l border-slate-100 bg-white group-hover:bg-blue-50/40"
        style={{ position: "sticky", right: 0, zIndex: 5, minWidth: "14rem" }}>
        <button type="button" onClick={() => onOpen(row.data)} className="text-right font-medium text-slate-900 hover:text-blue-700 hover:underline">
          {row.data.name}
        </button>
        {row.data.institution_kind && (
          <span className="mr-2 text-xs text-slate-500 bg-slate-50 border border-slate-200 rounded px-1.5 py-0.5" title="מוסד של משרד החינוך שאינו בית ספר">
            {row.data.institution_kind}
          </span>
        )}
      </td>
      {visibleCols.map((col, i) => (
        <td key={col.key} className={`px-4 py-2.5 text-slate-600${i < visibleCols.length - 1 ? " border-l border-slate-100" : ""}`}>
          {renderCell(row, col)}
        </td>
      ))}
    </tr>
  );
});

function DirectoryPreviewModal({ item, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function openCard(tab) {
    setBusy(true);
    setError("");
    try {
      const schoolId = item.school_id || await adoptDirectorySchool(item.directory_id, { view: true });
      navigate(`/school/${schoolId}${tab ? `?tab=${tab}` : ""}`);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  const rows = [
    ["סמל מוסד", item.symbol],
    ["יישוב", item.city],
    ["כתובת", item.address],
    ["טלפון", item.phone],
    ["שם מנהל/ת", item.principal_name],
    ["שלב חינוך", item.ministry_stage],
    ["מחוז", item.district],
    ["שכבות", compactSelection(item.grade_levels, GRADE_ORDER) || item.grades_raw],
    ["ימי לימוד", compactSelection(item.study_days, DAY_ORDER, d => DAY_LABEL[d])],
    ["פיקוח", item.supervision],
    ["מגזר", item.sector],
    ...PROFILE_SELECT_FIELDS.map(f => [f.label, profileFieldLabel(item, f.key)]),
    ["שנת ייסוד", item.founded_year],
    ["רשות", item.education_authority],
    ["בעלות", item.ownership_name],
  ];

  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4" onMouseDown={onClose}>
      <div
        ref={ref} role="dialog" aria-modal="true" aria-labelledby="directory-preview-title"
        onKeyDown={handleKeyDown} onMouseDown={e => e.stopPropagation()}
        className="bg-white rounded-2xl shadow-xl w-full max-w-lg p-6 max-h-[90vh] overflow-y-auto" dir="rtl"
      >
        <div className="flex items-start justify-between gap-3 mb-4">
          <div>
            <h2 id="directory-preview-title" className="text-lg font-bold text-slate-900">{item.name}</h2>
            {item.institution_kind && <p className="text-sm text-slate-500">{item.institution_kind} — מוסד של משרד החינוך שאינו בית ספר</p>}
            <div className="mt-1"><TagBadge tag={item.tag} /></div>
          </div>
          <button type="button" onClick={onClose} aria-label="סגירה" className="text-slate-400 hover:text-slate-700 p-1">
            <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M18 6 6 18M6 6l12 12" /></svg>
          </button>
        </div>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm mb-5">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-slate-500">{label}</dt>
              <dd className="text-slate-900">{value || "—"}</dd>
            </div>
          ))}
        </dl>
        {item.tag === "none" && (
          <p className="text-xs text-slate-500 mb-4">
            פתיחת הכרטיס יוצרת עותק פרטי של בית הספר בארגון שלכם. העותק לא יופיע בלוח הבית, ומה שתעדכנו בו נשאר רק אצלכם.
          </p>
        )}
        {error && <p role="alert" className="text-sm text-red-600 mb-3">{error}</p>}
        <div className="flex gap-2 justify-end">
          <button type="button" disabled={busy} onClick={() => openCard("meetings")}
            className="px-4 py-2 rounded-lg border border-slate-300 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">
            פגישות
          </button>
          <button type="button" disabled={busy} onClick={() => openCard(null)}
            className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 disabled:opacity-50">
            {busy ? "פותח…" : "פתח כרטיס"}
          </button>
        </div>
      </div>
    </div>
  );
}

// "עמודות להצגה" — the home screen's button and panel (portaled, so no container cuts it).
function ColumnPicker({ visible, onToggle, onSetAll }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [pos, setPos] = useState(null);
  const buttonRef = useRef(null);
  const menuRef = useRef(null);

  useLayoutEffect(() => {
    if (!open || !buttonRef.current) return;
    const r = buttonRef.current.getBoundingClientRect();
    setPos({ top: r.bottom + 6, left: Math.max(8, r.left) });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onDown(e) {
      if (!buttonRef.current?.contains(e.target) && !menuRef.current?.contains(e.target)) setOpen(false);
    }
    function onEsc(e) { if (e.key === "Escape") setOpen(false); }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onEsc);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onEsc); };
  }, [open]);

  const q = query.trim();
  const matches = COLUMNS.filter(c => !q || c.label.includes(q));
  return (
    <>
      <button ref={buttonRef} type="button" onClick={() => { setOpen(o => !o); setQuery(""); }} aria-expanded={open}
        className="flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-xl transition-all font-medium btn-ghost whitespace-nowrap">
        <svg aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="3" width="18" height="18" rx="2" />
          <line x1="9" y1="3" x2="9" y2="21" />
          <line x1="15" y1="3" x2="15" y2="21" />
        </svg>
        עמודות להצגה
      </button>
      {open && pos && createPortal(
        <div ref={menuRef} className="fixed z-50 glass-card rounded-xl py-2 shadow-lg" dir="rtl"
          style={{ top: pos.top, left: pos.left, minWidth: 560, maxWidth: "95vw" }} role="group" aria-label="עמודות להצגה">
          <div className="px-3 pb-2">
            <input type="search" autoFocus value={query} onChange={e => setQuery(e.target.value)} placeholder="חיפוש עמודה..."
              className="w-full text-sm border border-slate-200 rounded-lg px-3 py-1.5 outline-none focus:border-blue-400 bg-white"
              aria-label="חיפוש עמודה" />
          </div>
          <div className="px-2 max-h-[70vh] overflow-y-auto">
            {matches.length > 0 ? (
              <div className="grid grid-cols-3 gap-x-6 gap-y-0.5">
                {matches.map(col => (
                  <label key={col.key} className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-slate-50 cursor-pointer">
                    <input type="checkbox" checked={visible.includes(col.key)} onChange={() => onToggle(col.key)}
                      className="w-3.5 h-3.5 rounded accent-blue-600 flex-shrink-0" />
                    <span className="text-sm text-slate-700 whitespace-nowrap">{col.label}</span>
                  </label>
                ))}
              </div>
            ) : (
              <p className="text-xs text-slate-400 px-4 py-2">לא נמצאו עמודות</p>
            )}
          </div>
          <div className="flex justify-end gap-1 px-3 pt-2 mt-1 border-t border-slate-100">
            <button type="button" onClick={() => onSetAll(false)} className="text-xs text-slate-400 hover:text-slate-600 transition-colors px-2 py-1">
              נקה בחירה
            </button>
            <button type="button" onClick={() => onSetAll(true)} className="text-xs text-slate-400 hover:text-slate-600 transition-colors px-2 py-1">
              בחר הכל
            </button>
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}

export default function DirectoryPage() {
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [allItems, setAllItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(null);
  const [role, setRole] = useState(null);
  const [importing, setImporting] = useState(false);
  const [columnFilters, setColumnFilters] = useState({});
  const [sortSpecs, setSortSpecs] = useState([]);
  const [openFilterKey, setOpenFilterKey] = useState(null);
  const [colOrder, setColOrder] = useState(COLUMN_KEYS);
  const [colVisible, setColVisible] = useState(DEFAULT_VISIBLE);
  const [dragKey, setDragKey] = useState(null);
  const userIdRef = useRef(null);
  const allPrefsRef = useRef({});

  useEffect(() => {
    axios.get("/schools/users/me").then(r => setRole(r.data?.role || null)).catch(() => {});
  }, []);

  async function load() {
    setLoading(true);
    setError("");
    try {
      const res = await axios.get("/directory/schools-all");
      setAllItems(res.data.items || []);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "טעינת המאגר נכשלה. נסו שוב.");
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { load(); }, []);

  // Column order / visibility, saved per user on profiles.client_tables_prefs (like the
  // district / ownership tables). Unknown keys are dropped; new columns are added at the end.
  useEffect(() => {
    let cancelled = false;
    supabase.auth.getSession().then(({ data: { session } }) => {
      const uid = session?.user?.id;
      if (!uid || cancelled) return;
      userIdRef.current = uid;
      supabase.from("profiles").select("client_tables_prefs").eq("id", uid).single().then(({ data: prof }) => {
        if (cancelled) return;
        const all = prof?.client_tables_prefs || {};
        allPrefsRef.current = all;
        const p = all[PREFS_KEY];
        if (Array.isArray(p?.order)) {
          const order = p.order.filter(k => COLUMN_KEYS.includes(k));
          setColOrder([...order, ...COLUMN_KEYS.filter(k => !order.includes(k))]);
        }
        if (Array.isArray(p?.visible)) setColVisible(p.visible.filter(k => COLUMN_KEYS.includes(k)));
      });
    });
    return () => { cancelled = true; };
  }, []);

  function savePrefs(order, visible) {
    const uid = userIdRef.current;
    if (!uid) return;
    const next = { ...allPrefsRef.current, [PREFS_KEY]: { order, visible } };
    allPrefsRef.current = next;
    supabase.from("profiles").update({ client_tables_prefs: next }).eq("id", uid).then(() => {});
  }

  function toggleColumn(key) {
    const next = colVisible.includes(key) ? colVisible.filter(k => k !== key) : [...colVisible, key];
    setColVisible(next);
    savePrefs(colOrder, next);
  }

  function setAllColumns(on) {
    const next = on ? COLUMN_KEYS : [];
    setColVisible(next);
    savePrefs(colOrder, next);
  }

  function dropOn(targetKey) {
    if (!dragKey || dragKey === targetKey) return;
    const order = colOrder.filter(k => k !== dragKey);
    order.splice(order.indexOf(targetKey), 0, dragKey);
    setColOrder(order);
    savePrefs(order, colVisible);
  }

  const baseRows = useMemo(() => allItems.map(item => ({ data: item, filterValues: filterValuesFor(item) })), [allItems]);

  // The filter bar above the table (search + the fixed selects) — before the header filters.
  const barRows = useMemo(() => {
    const q = filters.q.trim();
    const city = filters.city.trim();
    return baseRows.filter(({ data: d }) => {
      if (q && ![d.name, d.symbol, d.city, d.principal_name, d.phone].some(v => v && textMatchesQuery(String(v), q))) return false;
      if (city && !(d.city || "").includes(city)) return false;
      if (filters.ministry_stage && d.ministry_stage !== filters.ministry_stage) return false;
      if (filters.district === NO_DISTRICT ? !!d.district : (filters.district && d.district !== filters.district)) return false;
      if (filters.supervision && d.supervision !== filters.supervision) return false;
      if (filters.sector && d.sector !== filters.sector) return false;
      return true;
    });
  }, [baseRows, filters]);

  const finalRows = useMemo(() => {
    const rows = barRows.filter(r => passesAllColumnFilters(r, columnFilters, FILTER_META));
    return sortSpecs.length ? [...rows].sort(buildRowComparator(sortSpecs, FILTER_META)) : rows;
  }, [barRows, columnFilters, sortSpecs]);

  const visibleCols = useMemo(
    () => colOrder.filter(k => colVisible.includes(k)).map(k => COLUMNS.find(c => c.key === k)).filter(Boolean),
    [colOrder, colVisible],
  );

  const valueFilterOptions = useMemo(() => {
    const out = {};
    for (const key of Object.keys(columnFilters)) {
      const vals = new Set();
      for (const r of baseRows) {
        const v = r.filterValues[key];
        for (const x of Array.isArray(v) ? v : [v]) vals.add(x === null || x === undefined || x === "" ? "__BLANK__" : String(x));
      }
      out[key] = [...vals];
    }
    return out;
  }, [columnFilters, baseRows]);

  const { scrollRef, virtualizer, items, padTop, padBottom } = useRowVirtualizer(finalRows, {
    estimateSize: 44, getItemKey: r => r.data.directory_id,
  });

  const setFilter = (key) => (e) => setFilters(prev => ({ ...prev, [key]: e.target.value }));
  const selectCls = "border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white";
  const barActive = Object.values(filters).some(v => v.trim());
  const hasFilter = barActive || Object.keys(columnFilters).length > 0;
  function clearAll() { setFilters(EMPTY_FILTERS); setColumnFilters({}); }

  return (
    <div dir="rtl" className="bg-scene min-h-screen">
      <Sidebar dark />
      <div style={{ marginRight: "var(--sidebar-w, 240px)", transition: "margin-right 0.25s cubic-bezier(0.4,0,0.2,1)" }}>
        <div className="mx-auto px-6 pt-10 pb-12 max-w-6xl">
          <div className="flex items-center justify-between gap-3 mb-1">
            <h1 className="text-2xl font-bold text-slate-900">מאגר בתי ספר</h1>
            {(role === "owner" || role === "manager") && (
              <button type="button" onClick={() => setImporting(true)}
                className="px-4 py-2 rounded-lg border border-slate-300 bg-white text-sm text-slate-700 hover:bg-slate-50">
                ייבוא פרטים מקובץ של הארגון
              </button>
            )}
          </div>
          <p className="text-sm text-slate-500 mb-6">
            כל בתי הספר בארץ, לפי הקובץ הרשמי של משרד החינוך. בתי ספר שהארגון עבד איתם מוצגים לפי הפרטים שלכם.
          </p>

          <div className="bg-white rounded-2xl border border-slate-200 p-4 mb-4 flex items-end gap-3">
            {/* One row: the search takes what's left, so the other filters and the column button
                always fit beside it. */}
            <div className="flex-1 min-w-[8rem]">
              <label htmlFor="dir-q" className="block text-xs text-slate-500 mb-1">חיפוש</label>
              <input id="dir-q" type="search" value={filters.q} onChange={setFilter("q")}
                placeholder="שם, סמל, יישוב, מנהל/ת או טלפון"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </div>
            <div className="w-32 flex-shrink-0">
              <label htmlFor="dir-city" className="block text-xs text-slate-500 mb-1">יישוב</label>
              <input id="dir-city" value={filters.city} onChange={setFilter("city")}
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </div>
            <div className="w-40 flex-shrink-0">
              <label htmlFor="dir-stage" className="block text-xs text-slate-500 mb-1">שלב חינוך</label>
              <select id="dir-stage" value={filters.ministry_stage} onChange={setFilter("ministry_stage")} className={`w-full ${selectCls}`}>
                <option value="">הכל</option>
                {STAGE_OPTIONS.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </div>
            <div className="w-36 flex-shrink-0">
              <label htmlFor="dir-district" className="block text-xs text-slate-500 mb-1">מחוז</label>
              <select id="dir-district" value={filters.district} onChange={setFilter("district")} className={`w-full ${selectCls}`}>
                <option value="">הכל</option>
                {DISTRICT_OPTIONS.map(v => <option key={v} value={v}>{v}</option>)}
                <option value={NO_DISTRICT}>ללא מחוז</option>
              </select>
            </div>
            <div className="w-28 flex-shrink-0">
              <label htmlFor="dir-supervision" className="block text-xs text-slate-500 mb-1">פיקוח</label>
              <select id="dir-supervision" value={filters.supervision} onChange={setFilter("supervision")} className={`w-full ${selectCls}`}>
                <option value="">הכל</option>
                {SUPERVISION_OPTIONS.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </div>
            <div className="w-24 flex-shrink-0">
              <label htmlFor="dir-sector" className="block text-xs text-slate-500 mb-1">מגזר</label>
              <select id="dir-sector" value={filters.sector} onChange={setFilter("sector")} className={`w-full ${selectCls}`}>
                <option value="">הכל</option>
                {SECTOR_OPTIONS.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </div>
            {/* At the left end, twice the filters' gap away from "מגזר" (gap + ps-3). */}
            <div className="ps-3 pb-0.5 flex-shrink-0">
              <ColumnPicker visible={colVisible} onToggle={toggleColumn} onSetAll={setAllColumns} />
            </div>
          </div>

          <div className="flex items-center justify-between mb-2 text-sm text-slate-500">
            <span aria-live="polite">
              {loading ? "" : hasFilter
                ? `מוצגים ${finalRows.length.toLocaleString("he-IL")} מתוך ${allItems.length.toLocaleString("he-IL")} בתי ספר`
                : `${allItems.length.toLocaleString("he-IL")} בתי ספר`}
            </span>
          </div>

          {hasFilter && !loading && (
            <div className="flex flex-wrap items-center gap-2 mb-3 px-3 py-2 rounded-xl bg-blue-50 border border-blue-100 text-sm" role="group" aria-label="סינונים פעילים בטבלה">
              <span className="font-medium text-blue-800">סינונים פעילים:</span>
              {Object.entries(columnFilters).map(([key, spec]) => {
                const meta = FILTER_META.find(c => c.key === key);
                const summary = describeColumnFilter(spec, meta?.fmt, valueFilterOptions[key]);
                return (
                  <span key={key} className="inline-flex items-center gap-1 pl-1 pr-2.5 py-0.5 rounded-full bg-white border border-blue-200 text-blue-800">
                    <span><span className="font-medium">{meta?.label || key}</span>{summary && `: ${summary}`}</span>
                    <button type="button" onClick={() => setColumnFilters(prev => { const n = { ...prev }; delete n[key]; return n; })}
                      className="w-5 h-5 rounded-full hover:bg-blue-100 leading-none" aria-label={`הסר סינון: ${meta?.label || key}`}>✕</button>
                  </span>
                );
              })}
              {barActive && <span className="text-blue-800">+ סינון בשורת החיפוש</span>}
              <button type="button" onClick={clearAll} className="mr-auto text-blue-700 underline hover:text-blue-900">נקה סינון</button>
            </div>
          )}

          {error && (
            <div role="alert" className="text-sm text-red-600 mb-3 flex items-center gap-3">
              {error}
              <button type="button" onClick={load} className="text-blue-600 hover:underline">נסו שוב</button>
            </div>
          )}

          <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
            {loading ? (
              <div role="status" aria-label="טוען את מאגר בתי הספר" className="py-10 flex flex-col items-center gap-2 text-sm text-slate-500">
                <span aria-hidden="true" className="w-6 h-6 border-2 border-blue-600 border-t-transparent rounded-full animate-spin" />
                טוען את מאגר בתי הספר…
              </div>
            ) : finalRows.length === 0 ? (
              <div className="px-4 py-10 text-center text-slate-500">
                {error ? "" : "לא נמצאו בתי ספר"}
                {hasFilter && !error && (
                  <div><button type="button" onClick={clearAll} className="mt-3 text-blue-600 hover:underline">נקה סינון</button></div>
                )}
              </div>
            ) : (
              <div ref={scrollRef} className="overflow-auto dash-scroll-x max-h-[70vh]">
                <table className="w-full text-sm border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 text-slate-600"
                      style={{ position: "sticky", top: 0, background: "rgba(248,250,252,0.97)", zIndex: 10, backdropFilter: "blur(8px)" }}>
                      <th scope="col" className="text-right font-medium px-4 py-2.5 border-l border-slate-200"
                        style={{ position: "sticky", right: 0, zIndex: 11, background: "rgba(248,250,252,0.97)", minWidth: "14rem" }}>
                        <div className="flex items-center justify-between gap-1">
                          <span>שם</span>
                          <ColumnHeaderFilter colDef={NAME_META} columnFilters={columnFilters} setColumnFilters={setColumnFilters}
                            sortSpecs={sortSpecs} setSortSpecs={setSortSpecs} openKey={openFilterKey} setOpenKey={setOpenFilterKey}
                            baseDisplayRows={barRows} allFilterMeta={FILTER_META} />
                        </div>
                      </th>
                      {visibleCols.map((col, i) => (
                        <th key={col.key} scope="col" draggable title="גרור לשינוי סדר"
                          onDragStart={e => { e.dataTransfer.effectAllowed = "move"; setDragKey(col.key); }}
                          onDragOver={e => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; }}
                          onDrop={e => { e.preventDefault(); dropOn(col.key); setDragKey(null); }}
                          onDragEnd={() => setDragKey(null)}
                          className={`text-right font-medium px-4 py-2.5 whitespace-nowrap select-none cursor-grab active:cursor-grabbing${i < visibleCols.length - 1 ? " border-l border-slate-200" : ""}${dragKey === col.key ? " opacity-30" : ""}`}>
                          <div className="flex items-center justify-between gap-1">
                            <span>{col.label}</span>
                            <ColumnHeaderFilter colDef={col} columnFilters={columnFilters} setColumnFilters={setColumnFilters}
                              sortSpecs={sortSpecs} setSortSpecs={setSortSpecs} openKey={openFilterKey} setOpenKey={setOpenFilterKey}
                              baseDisplayRows={barRows} allFilterMeta={FILTER_META} />
                          </div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <VirtualRows items={items} padTop={padTop} padBottom={padBottom} colSpan={visibleCols.length + 1}
                    measureElement={virtualizer.measureElement} rows={finalRows} rowKey={r => r.data.directory_id}>
                    {row => <DirectoryRow row={row} visibleCols={visibleCols} onOpen={setSelected} />}
                  </VirtualRows>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>
      {selected && <DirectoryPreviewModal item={selected} onClose={() => setSelected(null)} />}
      {importing && <DirectoryOrgImportModal onClose={() => { setImporting(false); load(); }} />}
    </div>
  );
}
