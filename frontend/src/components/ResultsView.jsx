import { useState, useEffect, useId, useRef, Fragment } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { PartialRowUpdatesModal } from "./PartialRowUpdatesModal";
import { PartialAmount, partialBalance } from "./PartialBalanceWarning";
import { UnknownCodesNotice, unknownCodesOf } from "./UnknownReportCodes";

// ---------------------------------------------------------------------------
// Column definitions
// ---------------------------------------------------------------------------

const TIKKON_CODES   = new Set([48,54,55,58,59,61,62,66,76,87,91,92,94,95,96,97,98,99,100,101,102,103,104,105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,127,136,137,138,139,140,141,142,148,150,152,154,156,158,160,162,164,165,167,169]);
const BEINAYIM_CODES = new Set([43,44,45,46,47,49,50,51,52,53,56,57,60,63,64,65,67,68,69,70,71,72,73,74,75,77,78,80,81,83,84,85,88,89,90,126,128,129,130,131,132,133,134,135,147,151,153,155,161,166,168]);

function splitByDivision(rows) {
  const tikkon = [], beinayim = [];
  for (const r of rows) {
    const code = Number(r["קוד דיווח"]);
    if (TIKKON_CODES.has(code)) tikkon.push(r);
    else beinayim.push(r);  // BEINAYIM, SHARED, and unknown all go to beinayim
  }
  return { tikkon, beinayim };
}

// A planned response with nothing reported yields one supplier with no name, number or amount —
// nothing to list (mirrors backend logic/tikhnun_exporter._is_placeholder_supplier).
function isPlaceholderSupplier(sup) {
  return !String(sup.supplier_name ?? "").trim() && !String(sup.supplier_number ?? "").trim() && !sup.total_amount;
}

// Finance rows with a report code the system doesn't know are left out of the comparison
// (summary.finance_rows_unknown_code) — that is not a stage filter, so they never make the
// file look like it covers "תיכון + יסודי/חטיבה".
function financeStageFilter(summary) {
  const unknown = summary?.finance_rows_unknown_code ?? 0;
  const knownTotal = (summary?.finance_rows_total ?? 0) - unknown;
  return { filtered: knownTotal !== summary?.finance_rows_checked, knownTotal, unknown };
}

function UnknownFinanceRowsLine({ summary, codes }) {
  const unknown = summary?.finance_rows_unknown_code ?? 0;
  if (!unknown) return null;
  return (
    <p className="text-xs" style={{ color: "#92400e" }}>
      {`${unknown} ${unknown === 1 ? "אסמכתה" : "אסמכתאות"} עם קוד דיווח לא מוכר (${codes.map(c => c.code).join(", ")}) לא ${unknown === 1 ? "נכללה" : "נכללו"} בהשוואה.`}
    </p>
  );
}

// Mirrors backend/zihuy_core.py normalize_budget_name() — used only as a fallback
// for kvua_rows saved before the "budget_norm" field was attached server-side.
const BUDGET_NAME_MAP = [
  [["חירום מחוזי", "גפן חירום", "חירום"], "גפן חירום"],
  [["גפ\"ן", "גפן"], "גפן"],
  [["תנופה לצפון", "תנופה"], "תנופה"],
  [["תקומה"], "תקומה"],
  [["דוקאטי", "סל דוקאטי"], "דוקאטי"],
  [["חינוך לסובלנות"], "חינוך לסובלנות"],
  [["קולות קוראים", "קול קורא"], "קולות קוראים"],
  [["פל\"ג", "פלג"], "פל\"ג"],
];
function normalizeBudgetNameJS(rawName) {
  if (!rawName) return rawName;
  const name = String(rawName).trim();
  for (const [keys, normalized] of BUDGET_NAME_MAP) {
    if (keys.some(key => name.includes(key))) return normalized;
  }
  return name;
}

const CODE_COL_STYLE = { width: "48px", minWidth: "48px", maxWidth: "48px", padding: "12px 6px", textAlign: "center", whiteSpace: "normal", wordBreak: "break-word" };

const UNIFIED_COLS = [
  { key: "קוד דיווח",   label: "קוד",          thStyle: CODE_COL_STYLE, tdStyle: { ...CODE_COL_STYLE, padding: "10px 6px" } },
  { key: "שם ספק",      label: "שם ספק"       },
  { key: "מספר אסמכתה", label: "מספר אסמכתא" },
  { key: "תאריך",       label: "תאריך",        noWrap: true },
  { key: "סכום",        label: "סכום פריט"    },
  { key: "תיאור",       label: "תיאור"        },
];

const REJECTED_COLS = [
  { key: "קוד דיווח",   label: "קוד",          thStyle: CODE_COL_STYLE, tdStyle: { ...CODE_COL_STYLE, padding: "10px 6px" } },
  { key: "שם ספק",      label: "שם ספק"       },
  { key: "מספר אסמכתה", label: "מספר אסמכתא" },
  { key: "תאריך",       label: "תאריך",        noWrap: true },
  { key: "סכום",        label: "סכום פריט"    },
  { key: "סיבת הדחייה", label: "סיבת הדחייה" },
];

const AMBIGUOUS_STAGE = "יסודי/חטיבת ביניים";

const STAGE_LABELS = {
  tikkon:   "תיכון",
  beinayim: AMBIGUOUS_STAGE,
  both:     `תיכון + ${AMBIGUOUS_STAGE}`,
};

const DIVISION_LABELS = {
  tikkon:   "חטיבה עליונה בלבד",
  beinayim: `${AMBIGUOUS_STAGE} בלבד`,
  both:     `${AMBIGUOUS_STAGE} + חטיבה עליונה`,
};

// Display-only: when the underlying value falls in the ambiguous יסודי/חטיבת-ביניים
// bucket (raw "beinayim" division code, or the literal "חטיבת ביניים" the tikhnun
// logic always emits for any non-תיכון plan), prefer a backend-resolved stage_override
// so the same school shows the same label everywhere. Otherwise the value is left as-is
// (e.g. תיכון / both), since those are already unambiguous.
function resolveStageLabel(rawValue, stageOverride) {
  if (rawValue === "beinayim") return stageOverride ?? STAGE_LABELS.beinayim;
  if (rawValue === "חטיבת ביניים") return stageOverride ?? AMBIGUOUS_STAGE;
  return rawValue;
}

function resolveDivisionLabel(rawValue, stageOverride) {
  if (rawValue === "beinayim") return stageOverride ? `${stageOverride} בלבד` : DIVISION_LABELS.beinayim;
  return DIVISION_LABELS[rawValue] ?? rawValue;
}

// Returns a copy of a tikhnun result object with school_stage / kvua_rows[].stage
// resolved for display, so every consumer downstream (סקירה, תקציב קבוע, section
// headers) already sees the unified label without each call site handling it.
function withResolvedTikhnunStage(tikhnun, stageOverride) {
  if (!tikhnun) return tikhnun;
  return {
    ...tikhnun,
    school_stage: resolveStageLabel(tikhnun.school_stage, stageOverride),
    kvua_rows: tikhnun.kvua_rows
      ? tikhnun.kvua_rows.map(r => ({ ...r, stage: resolveStageLabel(r.stage, stageOverride) }))
      : tikhnun.kvua_rows,
  };
}

// ---------------------------------------------------------------------------
// Tabs configuration
// ---------------------------------------------------------------------------

const TAB_IDS = ["hashva", "sikar", "rejected", "nopdf", "partial", "yozma", "nihul", "kvua"];
const TAB_LABELS_MAP = {
  hashva:   "השוואה גפן-כספים",
  sikar:    "סקירה",
  rejected: "אסמכתאות שנדחו",
  nopdf:    "ללא PDF",
  partial:  "טרם דווח",
  yozma:    "יוזמות וצרכים",
  nihul:    "ניהול ותפעול",
  kvua:     "תקציב קבוע",
};
// tabs disabled when no tikhnun data
const TIKHNUN_ONLY_TABS = ["kvua", "partial", "yozma", "nihul"];
// tabs disabled when tikhnun-only (no gefen execution data)
const GEFEN_ONLY_TABS = ["rejected", "nopdf", "partial"];

// English transliterations for downloaded-file names (requested so a multi-budget
// school's filename makes it unambiguous which budget/sections it covers without
// opening it). Keyed by the same normalized budget names tikhnun.budgets[].name /
// activeBudgetName already use, and the same section ids as TAB_LABELS_MAP.
const SECTION_NAME_EN = {
  hashva:   "Hashvaa divuach mul tochna kaspit",
  sikar:    "Skira",
  rejected: "Rejected",
  nopdf:    "Hasera Srika",
  partial:  "Divuach Haser",
  yozma:    "Yozmot",
  nihul:    "Nihul VeTiful",
  kvua:     "Taktziv Kavua",
};
const BUDGET_NAME_EN = {
  "גפן":             "Gefen",
  "תקומה":           "Tkuma",
  "תנופה":           "Tnufa",
  "דוקאטי":          "Dukati",
  'פל"ג':            "Peleg",
  "גפן חירום":       "Gefen Herum",
  "חינוך לסובלנות":  "Hinuch LeSovlanut",
  "קולות קוראים":    "Kolot korim",
};

// divisionLabel ("Tichon"/"Beinayim") disambiguates a six-year school's two separate
// per-division downloads, which could otherwise collide (e.g. both divisions named
// "Gefen - Skira.xlsx" if downloaded separately) — appended last, after the budget.
function buildDownloadFilename(activeBudgetName, sections, allPossibleTabs, ext, divisionLabel) {
  const budgetLabel = activeBudgetName ? (BUDGET_NAME_EN[activeBudgetName] ?? activeBudgetName) : null;
  const isAll = allPossibleTabs.length > 0
    && sections.length === allPossibleTabs.length
    && allPossibleTabs.every(t => sections.includes(t));
  const sectionsLabel = isAll
    ? "Kol HaBdikot"
    : sections.map(s => SECTION_NAME_EN[s] ?? s).join("+");
  let name = budgetLabel ? `${budgetLabel} - ${sectionsLabel}` : sectionsLabel;
  if (divisionLabel) name = `${name} - ${divisionLabel}`;
  return `${name}.${ext}`;
}

const DIVISION_LABEL_EN = { tikkon: "Tichon", beinayim: "Beinayim" };

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const PILL_STYLE = (active) => ({
  fontWeight: active ? 700 : 500,
  fontSize: "12px",
  padding: "4px 14px",
  borderRadius: "20px",
  border: `1.5px solid ${active ? "#0070F3" : "#e2e8f0"}`,
  background: active ? "#0070F3" : "transparent",
  color: active ? "white" : "#64748b",
  cursor: "pointer",
  transition: "all 0.15s",
});

function fmtNum(v) {
  if (v == null) return "";
  try { return Math.round(Number(v)).toLocaleString("he-IL"); } catch { return String(v); }
}

function fmtPct(v, decimals = 0) {
  if (v == null) return "";
  const pct = Number(v) * 100;
  return pct.toFixed(decimals) + "%";
}

function sumRowsAmount(rows) {
  return rows.reduce((s, r) => {
    const v = parseFloat((r["סכום"] || "0").replace(/,/g, "")) || 0;
    return s + v;
  }, 0);
}

// ---------------------------------------------------------------------------
// Shared UI atoms
// ---------------------------------------------------------------------------

function InfoGrid({ rows }) {
  return (
    <dl className="text-sm leading-relaxed" style={{ display: "grid", gridTemplateColumns: "auto 1fr", rowGap: "6px", columnGap: "10px" }}>
      {rows.filter(r => r.value != null).map(({ label, value, highlight, danger }) => (
        <Fragment key={label}>
          <dt className="text-slate-400 text-right whitespace-nowrap">{label}:</dt>
          <dd style={danger ? { fontWeight: 700, color: "#dc2626" } : highlight ? { fontWeight: 700, color: "#334155" } : { color: "#475569" }}>{value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}

function SummaryBlock({ title, children, index = 0 }) {
  return (
    <div className="anim-fade-up glass-card-dark rounded-2xl overflow-hidden h-full flex flex-col" style={{ animationDelay: `${index * 0.06}s` }}>
      <div className="px-5 py-3.5 border-b border-slate-100">
        <h3 className="text-xs font-700 text-slate-500 tracking-wide" style={{ fontWeight: 700 }}>{title}</h3>
      </div>
      <div className="px-5 py-4 flex-1">{children}</div>
    </div>
  );
}

function CountBadge({ count, totalAmount }) {
  const isZero = count === 0;
  return (
    <div className="flex items-center gap-3">
      {/* Amount — rightmost in RTL (first in JSX) */}
      {!isZero && totalAmount != null && (
        <span className="flex items-center gap-1 text-xs tabular-nums font-700" style={{ fontWeight: 700, color: "#1e293b" }}>
          <span className="text-slate-400 font-400" style={{ fontWeight: 400 }}>סה"כ</span>
          {Math.round(totalAmount).toLocaleString("he-IL")}
          <span style={{ color: "#64748b", fontWeight: 400 }}>₪</span>
        </span>
      )}
      {/* Count badge — leftmost in RTL (second in JSX) */}
      <span
        className="inline-flex items-center gap-1 px-3 py-1 rounded-full text-xs font-700"
        style={{ fontWeight: 700, background: isZero ? "#dcfce7" : "#fee2e2", color: isZero ? "#15803d" : "#dc2626" }}
      >
        {isZero ? "אין פערים" : `${count} רשומות`}
      </span>
    </div>
  );
}

function ResultTable({ title, rows, columns, index = 0, headerGradient, showSum }) {
  const thBg = headerGradient ?? "linear-gradient(135deg, #dc2626 0%, #b91c1c 100%)";
  const isEmpty = rows.length === 0;
  const totalAmount = showSum ? sumRowsAmount(rows) : null;
  return (
    <div className="anim-fade-up glass-card-dark rounded-2xl overflow-hidden" style={{ animationDelay: `${index * 0.1}s` }}>
      <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-slate-100">
        <h3 className="text-sm font-700 text-slate-700 text-right" style={{ fontWeight: 700 }}>{title}</h3>
        <CountBadge count={rows.length} totalAmount={totalAmount} />
      </div>
      {isEmpty ? (
        <div className="flex items-center justify-center gap-2 py-10">
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
            <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
            <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>אין פערים</span>
        </div>
      ) : (
        <div className="table-scroll">
          <table className="w-full text-sm border-collapse" dir="rtl">
            <thead>
              <tr>
                {columns.map(col => (
                  <th key={col.key}
                    scope="col"
                    className="text-right px-4 py-3 text-white text-xs font-700 whitespace-nowrap sticky top-0 z-10"
                    style={{ fontWeight: 700, background: thBg, letterSpacing: "0.02em", ...col.thStyle }}>
                    {col.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i} className="border-t border-slate-100 hover:bg-blue-50/40 transition-colors"
                  style={{ background: i % 2 === 0 ? "white" : "rgba(248,250,252,0.7)" }}>
                  {columns.map(col => (
                    <td key={col.key} className="px-4 py-2.5 text-right text-slate-700 align-middle"
                      style={col.tdStyle}>
                      <span className="block text-xs" style={{ wordBreak: col.noWrap ? "normal" : "break-word", whiteSpace: col.noWrap ? "nowrap" : "normal" }}>
                        {row[col.key] || <span className="text-slate-300">—</span>}
                      </span>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function GefenOnlyNotice({ title, index }) {
  return (
    <div className="anim-fade-up glass-card-dark rounded-2xl overflow-hidden" style={{ animationDelay: `${index * 0.1}s` }}>
      <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-slate-100">
        <h3 className="text-sm font-700 text-slate-700 text-right" style={{ fontWeight: 700 }}>{title}</h3>
      </div>
      <div className="flex items-center justify-center gap-2 py-10">
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
          <circle cx="8" cy="8" r="7" fill="#d97706" fillOpacity="0.15"/>
          <path d="M8 5v3.5M8 10.5v.5" stroke="#d97706" strokeWidth="1.8" strokeLinecap="round"/>
        </svg>
        <span className="text-sm font-700 text-amber-700" style={{ fontWeight: 700 }}>
          לא בוצעה בדיקה — לא הועלה קובץ מתוכנת הכספים
        </span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab bar
// ---------------------------------------------------------------------------

function TabBar({ activeTab, hasTikhnun, tikhnunOnly, getTabIssues, onTabClick }) {
  return (
    <div
      className="flex flex-nowrap gap-0.5"
      style={{ direction: "rtl", borderBottom: "2px solid rgba(226,232,240,0.8)" }}
    >
      {TAB_IDS.map(tab => {
        const disabled =
          (TIKHNUN_ONLY_TABS.includes(tab) && !hasTikhnun) ||
          (GEFEN_ONLY_TABS.includes(tab) && tikhnunOnly);
        const isActive = activeTab === tab;
        const hasIssues = !disabled && getTabIssues(tab);

        return (
          <button
            key={tab}
            onClick={() => !disabled && onTabClick(tab)}
            disabled={disabled}
            style={{
              fontWeight: isActive ? 700 : 500,
              fontSize: "12px",
              padding: "7px 8px",
              borderRadius: "8px 8px 0 0",
              border: "none",
              cursor: disabled ? "not-allowed" : "pointer",
              whiteSpace: "nowrap",
              transition: "all 0.15s",
              background: isActive ? "white" : "transparent",
              color: disabled ? "#cbd5e1" : isActive ? "#0f172a" : "#64748b",
              borderBottom: isActive ? "2px solid #0070F3" : "2px solid transparent",
              marginBottom: "-2px",
            }}
          >
            {TAB_LABELS_MAP[tab]}
            {hasIssues && (
              <span
                style={{
                  marginRight: "5px",
                  width: "6px",
                  height: "6px",
                  borderRadius: "50%",
                  background: "#dc2626",
                  display: "inline-block",
                  verticalAlign: "middle",
                  marginBottom: "2px",
                }}
              />
            )}
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Download selection modal
// ---------------------------------------------------------------------------

function DownloadSelectModal({ activeTab, availableTabs, onConfirm, onCancel }) {
  const otherTabs = availableTabs.filter(t => t !== activeTab);
  const allTabs = [activeTab, ...otherTabs];
  const [checked, setChecked] = useState(new Set([activeTab]));
  const { ref, handleKeyDown } = useFocusTrap(onCancel);

  function toggle(tab) {
    setChecked(prev => {
      const next = new Set(prev);
      if (next.has(tab)) { next.delete(tab); } else { next.add(tab); }
      return next;
    });
  }

  const allSelected = allTabs.every(t => checked.has(t));

  function handleSelectAll() {
    if (allSelected) {
      setChecked(new Set([activeTab]));
    } else {
      setChecked(new Set(allTabs));
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center px-4"
      style={{ background: "rgba(15,23,42,0.45)", backdropFilter: "blur(4px)" }}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="download-modal-title"
        onKeyDown={handleKeyDown}
        className="glass-card rounded-3xl p-6 max-w-sm w-full anim-fade-up text-right" dir="rtl">
        <h2 id="download-modal-title" className="text-base mb-4" style={{ fontWeight: 800, color: "#0f172a" }}>בחר לשוניות לייצוא</h2>
        <div className="flex flex-col gap-2.5 mb-5">
          <label className="flex items-center gap-3 cursor-default select-none">
            <input type="checkbox" checked readOnly className="w-4 h-4 accent-blue-600" />
            <span className="text-sm" style={{ fontWeight: 700 }}>{TAB_LABELS_MAP[activeTab]}</span>
            <span className="text-xs text-slate-400">(לשונית נוכחית)</span>
          </label>
          <label className="flex items-center gap-3 cursor-pointer select-none border-t border-slate-100 pt-2.5">
            <input type="checkbox" checked={allSelected} onChange={handleSelectAll} className="w-4 h-4 accent-blue-600" />
            <span className="text-sm" style={{ fontWeight: 600 }}>הכל</span>
          </label>
          {otherTabs.map(tab => (
            <label key={tab} className="flex items-center gap-3 cursor-pointer select-none">
              <input type="checkbox" checked={checked.has(tab)} onChange={() => toggle(tab)} className="w-4 h-4 accent-blue-600" />
              <span className="text-sm">{TAB_LABELS_MAP[tab]}</span>
            </label>
          ))}
        </div>
        <div className="flex gap-2">
          <button onClick={() => onConfirm([...checked])} className="btn-blue flex-1 py-2.5 text-sm">אישור</button>
          <button onClick={onCancel}
            className="flex-1 py-2.5 text-sm rounded-xl transition-all"
            style={{ fontWeight: 600, border: "1.5px solid #e2e8f0", color: "#64748b" }}>
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Download bar (per-tab)
// ---------------------------------------------------------------------------

function DownloadIcon() {
  return (
    <svg aria-hidden="true" width="15" height="15" viewBox="0 0 17 17" fill="none" className="flex-shrink-0">
      <path d="M8.5 2v9M5 8l3.5 3.5L12 8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
      <path d="M2 13.5h13" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/>
    </svg>
  );
}

function Spinner({ dark }) {
  return (
    <span className="w-4 h-4 rounded-full flex-shrink-0"
      style={{
        border: dark ? "2px solid rgba(0,0,0,0.15)" : "2px solid rgba(255,255,255,0.3)",
        borderTopColor: dark ? "#b91c1c" : "white",
        animation: "spin-smooth 0.7s linear infinite",
      }}
    />
  );
}

function TabDownloadBar({ activeTab, runId, hasTikhnun, tikhnunOnly, yozmaMultiplier, yozmaUnresolved, onNeedYozmaAnswer, availableTabs, onNewRun, activeBudgetName, division, showNewRunButton = true }) {
  const [yozmaBlocked, setYozmaBlocked] = useState(false);
  const [dlExcel, setDlExcel] = useState(false);
  const [dlPdf,   setDlPdf]   = useState(false);
  const [pdfErr,  setPdfErr]  = useState(false);
  const [modal,   setModal]   = useState(null); // null | "excel" | "pdf"

  const isTikhnunTab = TIKHNUN_ONLY_TABS.includes(activeTab);
  const divisionLabel = division ? DIVISION_LABEL_EN[division] : null;

  function resolveUrls(sections) {
    // division is omitted entirely for a single-division school (undefined/null) — the
    // backend's division param defaults to None there, identical to before this existed.
    const extraParams = (activeBudgetName ? `budget=${encodeURIComponent(activeBudgetName)}` : "")
      + (division ? `${activeBudgetName ? "&" : ""}division=${encodeURIComponent(division)}` : "");
    const ampParams = extraParams ? `&${extraParams}` : "";
    const qParams = extraParams ? `?${extraParams}` : "";
    const allPossibleTabs = [activeTab, ...availableTabs];
    const excelName = buildDownloadFilename(activeBudgetName, sections, allPossibleTabs, "xlsx", divisionLabel);
    const pdfName   = buildDownloadFilename(activeBudgetName, sections, allPossibleTabs, "pdf", divisionLabel);
    if (sections.length === 1) {
      const s = sections[0];
      const isTk = TIKHNUN_ONLY_TABS.includes(s);
      return {
        excelUrl: isTk ? `/analyze/download-tikhnun/${runId}?section=${s}&multiplier=${yozmaMultiplier}${ampParams}` : `/analyze/download/${runId}${qParams}`,
        pdfUrl:   isTk ? `/analyze/pdf-tikhnun/${runId}?section=${s}&multiplier=${yozmaMultiplier}${ampParams}` : `/analyze/pdf/${runId}?section=${s}${ampParams}`,
        excelName,
        pdfName,
      };
    }
    const sp = sections.join(",");
    return {
      excelUrl: `/analyze/excel-combined/${runId}?sections=${sp}&multiplier=${yozmaMultiplier}${ampParams}`,
      pdfUrl:   `/analyze/pdf-combined/${runId}?sections=${sp}&multiplier=${yozmaMultiplier}${ampParams}`,
      excelName,
      pdfName,
    };
  }

  async function doDownload(type, sections) {
    // יוזמות depends on the 30%/40% answer — never download it on a guessed percentage.
    if (hasTikhnun && yozmaUnresolved && sections.includes("yozma")) {
      setYozmaBlocked(true);
      onNeedYozmaAnswer?.();
      return;
    }
    setYozmaBlocked(false);
    const { excelUrl, pdfUrl, excelName, pdfName } = resolveUrls(sections);
    if (type === "excel") {
      setDlExcel(true);
      try {
        const res = await axios.get(excelUrl, { responseType: "blob" });
        const url = URL.createObjectURL(res.data);
        const a = document.createElement("a");
        a.href = url; a.download = excelName; a.click();
        URL.revokeObjectURL(url);
      } catch {}
      finally { setDlExcel(false); }
    } else {
      setPdfErr(false);
      setDlPdf(true);
      try {
        const res = await axios.get(pdfUrl, { responseType: "blob" });
        const url = URL.createObjectURL(new Blob([res.data], { type: "application/pdf" }));
        const a = document.createElement("a");
        a.href = url; a.download = pdfName;
        document.body.appendChild(a); a.click(); document.body.removeChild(a);
        URL.revokeObjectURL(url);
      } catch {
        setPdfErr(true);
        setTimeout(() => setPdfErr(false), 3000);
      } finally { setDlPdf(false); }
    }
  }

  function handleExcelClick() {
    if (dlExcel || dlPdf) return;
    if (availableTabs.length > 0) { setModal("excel"); }
    else { doDownload("excel", [activeTab]); }
  }

  function handlePdfClick() {
    if (dlExcel || dlPdf) return;
    if (availableTabs.length > 0) { setModal("pdf"); }
    else { doDownload("pdf", [activeTab]); }
  }

  function handleModalConfirm(sections) {
    const type = modal;
    setModal(null);
    doDownload(type, sections);
  }

  return (
    <>
      {modal && (
        <DownloadSelectModal
          activeTab={activeTab}
          availableTabs={availableTabs}
          onConfirm={handleModalConfirm}
          onCancel={() => setModal(null)}
        />
      )}
      {yozmaBlocked && yozmaUnresolved && (
        <p role="alert" className="text-sm text-center" style={{ color: "#92400e" }}>
          כדי להוריד את "יוזמות וצרכים" יש לענות קודם אם המוסד עמד במודל התמרוץ (30% או 40%).
        </p>
      )}
      <div className="flex justify-center gap-3 mt-2 anim-fade-up-4 flex-wrap items-center">
        <button onClick={handleExcelClick} disabled={dlExcel || dlPdf}
          className="flex items-center gap-2 px-6 py-3 text-sm rounded-full transition-all"
          style={{ fontWeight: 700, background: "rgba(34,197,94,0.09)", color: "#16a34a", border: "1.5px solid rgba(34,197,94,0.28)" }}>
          {dlExcel ? <><Spinner dark /><span>מוריד...</span></> : <><DownloadIcon /><span>הורד קובץ Excel</span></>}
        </button>

        {(!isTikhnunTab || hasTikhnun) && (
          <button onClick={handlePdfClick} disabled={dlExcel || dlPdf}
            className="flex items-center gap-2 px-6 py-3 text-sm rounded-full transition-all"
            style={{ fontWeight: 700, background: pdfErr ? "#fee2e2" : "rgba(239,68,68,0.08)", color: "#dc2626", border: "1.5px solid rgba(239,68,68,0.25)" }}>
            {dlPdf ? <><Spinner dark /><span>מוריד...</span></> : pdfErr ? <span>שגיאה, נסה שוב</span> : <><DownloadIcon /><span>הורד קובץ PDF</span></>}
          </button>
        )}

        {showNewRunButton && (
          <button onClick={onNewRun} className="btn-ghost flex items-center gap-2 px-5 py-3 text-sm font-600" style={{ fontWeight: 600 }}>
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 15 15" fill="none" className="flex-shrink-0">
              <path d="M7.5 2v11M2 7.5h11" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/>
            </svg>
            בדיקה חדשה
          </button>
        )}
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Yozma dialog
// ---------------------------------------------------------------------------

function YozmaDialog({ targetYear, divisionLabel, onAnswer, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const suffix = divisionLabel ? ` עבור ${divisionLabel}` : "";
  const questionText = targetYear
    ? `האם המוסד עמד במודל התמרוץ ${targetYear}${suffix}?`
    : `האם המוסד עמד במודל התמרוץ בשנת הלימודים הקודמת${suffix}?`;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center px-4"
      style={{ background: "rgba(15,23,42,0.45)", backdropFilter: "blur(4px)" }}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="yozma-modal-title"
        onKeyDown={handleKeyDown}
        className="glass-card rounded-3xl p-7 max-w-sm w-full anim-fade-up text-right" dir="rtl">
        <div className="w-11 h-11 rounded-2xl flex items-center justify-center mb-4" style={{ background: "rgba(0,112,243,0.09)" }}>
          <svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" fill="none">
            <circle cx="10" cy="10" r="8" stroke="#0070F3" strokeWidth="1.6"/>
            <path d="M10 6.5c0-1.1.9-2 2-2a2 2 0 0 1 1.4 3.4L10 11" stroke="#0070F3" strokeWidth="1.5" strokeLinecap="round"/>
            <circle cx="10" cy="14" r=".8" fill="#0070F3"/>
          </svg>
        </div>
        <h2 id="yozma-modal-title" className="text-base font-800 mb-3" style={{ fontWeight: 800, color: "#0f172a" }}>
          {questionText}
        </h2>
        <p className="text-sm text-slate-600 leading-relaxed mb-6">
          תשובתך תשפיע על חישוב תקציב היוזמות המקסימלי (30% לעומת 40%).
        </p>
        <div className="flex gap-2 flex-col">
          <button onClick={() => onAnswer("yes")}
            className="btn-blue py-2.5 text-sm w-full">
            כן — עמד במודל התמרוץ
          </button>
          <button onClick={() => onAnswer("no")}
            className="flex items-center justify-center py-2.5 text-sm w-full rounded-xl transition-all"
            style={{ fontWeight: 600, border: "1.5px solid #e2e8f0", color: "#64748b" }}>
            לא
          </button>
          <button onClick={onCancel}
            className="flex items-center justify-center py-2.5 text-sm w-full rounded-xl transition-all"
            style={{ fontWeight: 600, border: "1.5px solid #e2e8f0", color: "#64748b" }}>
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

function YozmaDualDialog({ tikkonLabel, beinayimLabel, targetYear, onAnswer, onCancel }) {
  const [tikkonAns,   setTikkonAns]   = useState(null);
  const [beinayimAns, setBeinayimAns] = useState(null);
  const canConfirm = tikkonAns !== null && beinayimAns !== null;
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  const questionText = targetYear
    ? `האם המוסד עמד במודל התמרוץ ${targetYear}?`
    : "האם המוסד עמד במודל התמרוץ בשנת הלימודים הקודמת?";

  const AnswerRow = ({ label, value, onChange }) => (
    <div className="mb-4">
      <p className="text-xs font-700 text-slate-500 mb-2" style={{ fontWeight: 700 }}>{label}</p>
      <div className="flex gap-2">
        {["yes", "no"].map(opt => (
          <button key={opt} onClick={() => onChange(opt)}
            className="flex-1 py-2 text-sm rounded-xl transition-all"
            style={{
              fontWeight: 600,
              background: value === opt ? "#0070F3" : "transparent",
              color: value === opt ? "white" : "#64748b",
              border: value === opt ? "1.5px solid #0070F3" : "1.5px solid #e2e8f0",
            }}>
            {opt === "yes" ? "כן" : "לא"}
          </button>
        ))}
      </div>
    </div>
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center px-4"
      style={{ background: "rgba(15,23,42,0.45)", backdropFilter: "blur(4px)" }}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="yozma-dual-modal-title"
        onKeyDown={handleKeyDown}
        className="glass-card rounded-3xl p-7 max-w-sm w-full anim-fade-up text-right" dir="rtl">
        <div className="w-11 h-11 rounded-2xl flex items-center justify-center mb-4" style={{ background: "rgba(0,112,243,0.09)" }}>
          <svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" fill="none">
            <circle cx="10" cy="10" r="8" stroke="#0070F3" strokeWidth="1.6"/>
            <path d="M10 6.5c0-1.1.9-2 2-2a2 2 0 0 1 1.4 3.4L10 11" stroke="#0070F3" strokeWidth="1.5" strokeLinecap="round"/>
            <circle cx="10" cy="14" r=".8" fill="#0070F3"/>
          </svg>
        </div>
        <h2 id="yozma-dual-modal-title" className="text-base font-800 mb-2" style={{ fontWeight: 800, color: "#0f172a" }}>
          {questionText}
        </h2>
        <p className="text-sm text-slate-600 leading-relaxed mb-5">
          בחר עבור כל חטיבה בנפרד — תשובתך תשפיע על חישוב תקציב היוזמות המקסימלי (30% לעומת 40%).
        </p>
        <AnswerRow label={tikkonLabel}   value={tikkonAns}   onChange={setTikkonAns}   />
        <AnswerRow label={beinayimLabel} value={beinayimAns} onChange={setBeinayimAns} />
        <div className="flex gap-2 mt-1">
          <button onClick={() => canConfirm && onAnswer(tikkonAns, beinayimAns)}
            disabled={!canConfirm}
            className="btn-blue flex-1 py-2.5 text-sm"
            style={{ opacity: canConfirm ? 1 : 0.45 }}>
            אישור
          </button>
          <button onClick={onCancel}
            className="flex-1 py-2.5 text-sm rounded-xl transition-all"
            style={{ fontWeight: 600, border: "1.5px solid #e2e8f0", color: "#64748b" }}>
            ביטול
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tikhnun tab content components
// ---------------------------------------------------------------------------

// A division's title in a two-plan result. "שלב מוסד" is the whole institution's stage, so a
// combined one ('חט"ב + עליונה') is the same on both plans — then the division the server
// assigned the plan to (by its report codes) names it instead.
const COMBINED_STAGE_LABELS = { tikkon: "חטיבה עליונה", beinayim: "חטיבת ביניים" };
function dualLabel(tikhnun, division) {
  const stage = tikhnun?.school_stage;
  if (!stage || (stage !== "תיכון" && stage.includes("עליונה"))) return COMBINED_STAGE_LABELS[division];
  return stage;
}

function DualTikhnunSection({ label, children }) {
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3 px-1">
        <div className="h-px flex-1 bg-slate-200" />
        <span className="text-xs font-700 text-slate-500 tracking-widest px-2"
          style={{ fontWeight: 700, whiteSpace: "nowrap" }}>{label}</span>
        <div className="h-px flex-1 bg-slate-200" />
      </div>
      {children}
    </div>
  );
}

function NoTikhnunNotice() {
  return (
    <div className="glass-card-dark rounded-2xl overflow-hidden">
      <div className="flex items-center justify-center gap-2 py-14">
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
          <circle cx="8" cy="8" r="7" fill="#d97706" fillOpacity="0.15"/>
          <path d="M8 5v3.5M8 10.5v.5" stroke="#d97706" strokeWidth="1.8" strokeLinecap="round"/>
        </svg>
        <span className="text-sm font-700 text-amber-700" style={{ fontWeight: 700 }}>
          לא הועלה קובץ תכנון תקציבי
        </span>
      </div>
    </div>
  );
}

function OverviewRow({ label, value, red, bold }) {
  return (
    <div className="flex items-center justify-between py-2.5 border-b border-slate-100 last:border-0">
      <span className="text-sm font-500 text-slate-500" style={{ fontWeight: 500 }}>{label}</span>
      <span className="text-sm font-700 tabular-nums"
        style={{ fontWeight: bold ? 700 : 600, color: red ? "#dc2626" : "#1e293b" }}>
        {value}
      </span>
    </div>
  );
}

function SikarTab({ tikhnun, activeBudgetName: propName, setActiveBudgetName: propSetter }) {
  const [localName, setLocalName] = useState(null);
  const activeBudgetName = propName !== undefined ? propName : localName;
  const setActiveBudgetName = propSetter ?? setLocalName;
  if (!tikhnun) return <NoTikhnunNotice />;

  const budgets = tikhnun.budgets;
  const isMultiBudget = budgets && budgets.length > 1;

  if (isMultiBudget) {
    const bud = budgets.find(b => b.name === activeBudgetName) ?? budgets[0];
    const ov = bud.overview ?? {};
    return (
      <div className="flex flex-col gap-4">
        {/* Budget selector pills */}
        <div className="flex gap-2 flex-wrap" dir="rtl">
          {budgets.map((b, i) => (
            <button
              key={i}
              onClick={() => setActiveBudgetName(b.name)}
              style={{
                fontWeight: bud.name === b.name ? 700 : 500,
                fontSize: "12px",
                padding: "4px 14px",
                borderRadius: "20px",
                border: `1.5px solid ${bud.name === b.name ? "#0070F3" : "#e2e8f0"}`,
                background: bud.name === b.name ? "#0070F3" : "transparent",
                color: bud.name === b.name ? "white" : "#64748b",
                cursor: "pointer",
                transition: "all 0.15s",
              }}
            >
              {b.name}
            </button>
          ))}
        </div>

        <div className="glass-card-dark rounded-2xl overflow-hidden">
          <div className="flex" dir="rtl">
            <div className="flex-1 px-5 py-4">
              <h3 className="text-xs font-700 text-slate-500 tracking-wide mb-3" style={{ fontWeight: 700 }}>פרטי מוסד</h3>
              <InfoGrid rows={[
                { label: "שם מוסד",  value: tikhnun.school_name },
                { label: "סמל מוסד", value: tikhnun.school_code },
                { label: "שלב מוסד", value: tikhnun.school_stage },
              ]} />
            </div>
            <div className="w-px bg-slate-100 self-stretch" />
            <div className="flex-1 px-5 py-4">
              <h3 className="text-xs font-700 text-slate-500 tracking-wide mb-3" style={{ fontWeight: 700 }}>תקציב {bud.name}</h3>
              <InfoGrid rows={[
                { label: "סוג תקציב",   value: bud.name },
                { label: "גובה תקציב",  value: fmtNum(ov.budget) },
                { label: "סכום שתוכנן", value: fmtNum(ov.planned) },
                { label: "אחוז תכנון",  value: fmtPct(ov.pct_plan, 2) },
              ]} />
            </div>
          </div>
        </div>

        {tikhnun.has_doch && (
          <SummaryBlock title="דיווח" index={1}>
            <InfoGrid rows={[
              { label: "סכום חייב בדיווח",          value: fmtNum(ov.sum_chayav) },
              { label: "סכום שדווח",                 value: fmtNum(ov.sum_divuach) },
              { label: "אחוז דיווח (כללי)",          value: fmtPct(ov.pct_divuach, 0) },
              ...(ov.pct_tanuz != null
                ? [{ label: "אחוז דיווח למודל תמרוץ", value: fmtPct(ov.pct_tanuz, 2), highlight: true }]
                : []),
            ]} />
          </SummaryBlock>
        )}
      </div>
    );
  }

  // Single budget — existing display
  const ov = tikhnun.overview ?? {};
  const hasDoch = tikhnun.has_doch;

  return (
    <div className="flex flex-col gap-4">
      {/* Top row: פרטי מוסד (right) | קו | תקציב (left) */}
      <div className="glass-card-dark rounded-2xl overflow-hidden">
        <div className="flex" dir="rtl">
          <div className="flex-1 px-5 py-4">
            <h3 className="text-xs font-700 text-slate-500 tracking-wide mb-3" style={{ fontWeight: 700 }}>פרטי מוסד</h3>
            <InfoGrid rows={[
              { label: "שם מוסד",  value: tikhnun.school_name },
              { label: "סמל מוסד", value: tikhnun.school_code },
              { label: "שלב מוסד", value: tikhnun.school_stage },
            ]} />
          </div>
          <div className="w-px bg-slate-100 self-stretch" />
          <div className="flex-1 px-5 py-4">
            <h3 className="text-xs font-700 text-slate-500 tracking-wide mb-3" style={{ fontWeight: 700 }}>תקציב</h3>
            <InfoGrid rows={[
              { label: "תקציב גפן",                value: fmtNum(ov.budget) },
              { label: "סכום שתוכנן",              value: fmtNum(ov.planned) },
              { label: "אחוז תכנון",               value: fmtPct(ov.budget > 0 ? ov.planned / ov.budget : null, 2) },
              { label: "תקציב קבוע שנותר לתכנון", value: fmtNum(ov.fixed_gap_abs) },
              { label: "תקציב גמיש שנותר לתכנון", value: fmtNum(ov.flexible_remaining),
                highlight: ov.flexible_remaining < 0 },
            ]} />
          </div>
        </div>
      </div>

      {/* Bottom: דיווח — full width */}
      {hasDoch && (
        <SummaryBlock title="דיווח" index={1}>
          <InfoGrid rows={[
            { label: "סכום חייב בדיווח",          value: fmtNum(ov.sum_chayav) },
            { label: "סכום שדווח",                 value: fmtNum(ov.sum_divuach) },
            { label: "אחוז דיווח (כללי)",          value: fmtPct(ov.pct_divuach, 0) },
            ...(ov.pct_tanuz != null
              ? [{ label: "אחוז דיווח למודל תמרוץ", value: fmtPct(ov.pct_tanuz, 2), highlight: true }]
              : []),
          ]} />
        </SummaryBlock>
      )}
    </div>
  );
}

function KvuaTab({ tikhnun, activeBudgetName: propName, setActiveBudgetName: propSetter }) {
  const [localName, setLocalName] = useState(null);
  const activeBudgetName = propName !== undefined ? propName : localName;
  const setActiveBudgetName = propSetter ?? setLocalName;
  const [openRows, setOpenRows] = useState(new Set());
  const idPrefix = useId();
  function toggleRow(key) {
    setOpenRows(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });
  }

  if (!tikhnun) return <NoTikhnunNotice />;
  const allRows = tikhnun.kvua_rows ?? [];
  const budgets = tikhnun.budgets;
  const isMultiBudget = budgets && budgets.length > 1;
  const selectedBudget = isMultiBudget
    ? (budgets.find(b => b.name === activeBudgetName)?.name ?? budgets[0]?.name)
    : null;
  const rows = selectedBudget
    ? allRows.filter(r => (r.budget_norm ?? normalizeBudgetNameJS(r.budget_type)) === selectedBudget)
    : allRows;
  const hasMulti = !isMultiBudget && tikhnun.has_multiple_budget_types;
  const totalKvua    = rows.reduce((s, r) => s + (r.kvua    ?? 0), 0);
  const totalTikhnun = rows.reduce((s, r) => s + (r.tikhnun ?? 0), 0);
  const totalHefresh = rows.reduce((s, r) => s + (r.hefresh ?? 0), 0);
  const fixedTotals = kvuaFixedTotals(allRows);

  const pillsEl = isMultiBudget ? (
    <div className="flex gap-2 flex-wrap" dir="rtl">
      {budgets.map((b, i) => (
        <button
          key={i}
          onClick={() => setActiveBudgetName(b.name)}
          style={{
            fontWeight: selectedBudget === b.name ? 700 : 500,
            fontSize: "12px",
            padding: "4px 14px",
            borderRadius: "20px",
            border: `1.5px solid ${selectedBudget === b.name ? "#0070F3" : "#e2e8f0"}`,
            background: selectedBudget === b.name ? "#0070F3" : "transparent",
            color: selectedBudget === b.name ? "white" : "#64748b",
            cursor: "pointer",
            transition: "all 0.15s",
          }}
        >
          {b.name}
        </button>
      ))}
    </div>
  ) : null;

  return (
    <div className="flex flex-col gap-3">
      {pillsEl}
      <div className="glass-card-dark rounded-2xl overflow-hidden">
      {/* No height limit: the box grows and shrinks with the rows opened, never scrolls inside. */}
      <div className="overflow-x-auto rounded-[0.875rem] border border-slate-200">
        {/* Fixed column widths: opening a row (its panel spans all columns) never resizes them. */}
        <table className="w-full text-sm border-collapse" dir="rtl" style={{ tableLayout: "fixed", minWidth: "760px" }}>
          {kvuaColGroup(hasMulti ? [10, 10, 20, 20, 13, 13, 14] : [11, 23, 22, 14, 14, 16])}
          <thead>
            <tr>
              {hasMulti && <th scope="col" className="text-right px-4 py-3 text-white text-xs font-700 whitespace-nowrap sticky top-0 z-10"
                style={{ fontWeight: 700, background: "linear-gradient(135deg, #0c237d 0%, #091a60 100%)" }}>סוג תקציב</th>}
              {["שלב חינוך", "סל", "תת סל", "תקציב קבוע", "תקציב שתוכנן", "הפרש שלא תוכנן"].map(h => (
                <th key={h} scope="col" className="text-right px-4 py-3 text-white text-xs font-700 whitespace-nowrap sticky top-0 z-10"
                  style={{ fontWeight: 700, background: "linear-gradient(135deg, #0c237d 0%, #091a60 100%)" }}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => {
              const rowKey = `${row.budget_type}|${row.stage}|${row.sal}|${row.tatsub}`;
              const panelId = `${idPrefix}-kvua-plans-${i}`;
              // "רווחת התלמיד" only shows a note, so it opens in old checks too.
              const hasPlans = Array.isArray(row.plans) || isKvuaWelfareRow(row);
              const isOpen = hasPlans && openRows.has(rowKey);
              return (
              <Fragment key={rowKey}>
              <tr className={hasPlans ? "cursor-pointer hover:bg-blue-50/40" : undefined}
                style={{ background: i % 2 === 0 ? "white" : "rgba(248,250,252,0.7)", borderTop: i > 0 ? KVUA_ROW_LINE : undefined }}
                onClick={hasPlans ? () => toggleRow(rowKey) : undefined}
                title={hasPlans ? undefined : "לפירוט התוכניות יש לעדכן את הבדיקה"}>
                {hasMulti && <td className="px-4 py-2.5 text-right text-slate-600 text-xs">{row.budget_type}</td>}
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs">
                  <span className="inline-flex items-center gap-2">
                    {hasPlans && (
                      <button type="button" onClick={e => { e.stopPropagation(); toggleRow(rowKey); }}
                        aria-expanded={isOpen} aria-controls={panelId}
                        aria-label={`${isOpen ? "סגור" : "הצג"} את התוכניות של ${row.tatsub || row.sal}`}
                        style={{ background: "none", border: "none", cursor: "pointer", padding: 0, display: "inline-flex" }}>
                        <svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none"
                          style={{ transform: isOpen ? "rotate(180deg)" : "rotate(0deg)", transition: "transform 0.2s" }}>
                          <path d="M4 6l4 4 4-4" stroke="#64748b" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"/>
                        </svg>
                      </button>
                    )}
                    {row.stage}
                  </span>
                </td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs">{row.sal}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs">{row.tatsub}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(row.kvua)}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(row.tikhnun)}</td>
                <td className="px-4 py-2.5 text-right text-xs tabular-nums font-700"
                  style={{ fontWeight: 700, color: row.hefresh < 0 ? "#dc2626" : "#1e293b" }}>
                  {fmtNum(row.hefresh)}
                </td>
              </tr>
              {isOpen && (
                <tr>
                  <td colSpan={hasMulti ? 7 : 6} className="p-0">
                    <KvuaPlansPanel id={panelId} row={row} fixedTotals={fixedTotals} />
                  </td>
                </tr>
              )}
              </Fragment>
              );
            })}
            <tr style={{ background: "#E8EDF5", borderTop: KVUA_ROW_LINE }}>
              {hasMulti && <td className="px-4 py-2.5" />}
              <td className="px-4 py-2.5 text-right text-sm font-700" style={{ fontWeight: 700 }} colSpan={2}>סה"כ</td>
              <td className="px-4 py-2.5" />
              <td className="px-4 py-2.5 text-right text-sm font-700 tabular-nums" style={{ fontWeight: 700 }}>{fmtNum(totalKvua)}</td>
              <td className="px-4 py-2.5 text-right text-sm font-700 tabular-nums" style={{ fontWeight: 700 }}>{fmtNum(totalTikhnun)}</td>
              <td className="px-4 py-2.5 text-right text-sm font-700 tabular-nums"
                style={{ fontWeight: 700, color: totalHefresh < 0 ? "#dc2626" : "#1e293b" }}>
                {fmtNum(totalHefresh)}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      </div>
    </div>
  );
}

// A split plan's identity across the check's fixed-budget rows (same budget, code,
// number, name and whole-plan amount).
function kvuaPlanIdent(row, p) {
  const bn = row.budget_norm ?? normalizeBudgetNameJS(row.budget_type);
  return `${bn}|${p.rcode}|${p.mispnum}|${p.name}|${Math.round(p.split?.plan_total ?? 0)}`;
}

// {ident: the split plan's planned amount in all fixed-budget rows}; the rest of the
// plan's amount is in flexible baskets.
function kvuaFixedTotals(rows) {
  const out = {};
  for (const row of rows) {
    for (const p of row.plans || []) {
      if (!p.split) continue;
      const k = kvuaPlanIdent(row, p);
      out[k] = (out[k] ?? 0) + (p.tikhnun ?? 0);
    }
  }
  return out;
}

const KVUA_PANEL_BG = "#FFFBE6";
// Between the main table's rows (each one a sub-basket that opens).
const KVUA_ROW_LINE = "1px solid #000";
// One column grid for the plan tables, so "מספר מענה" and "תכנון" line up in all of them:
// קוד, שם מענה, מספר מענה, תכנון, דיווח, הפרש, אחוז דיווח (percent of the panel's width).
const KVUA_COLS = [5, 35, 14, 12, 12, 12, 10];
const kvuaColGroup = cols => <colgroup>{cols.map((w, i) => <col key={i} style={{ width: `${w}%` }} />)}</colgroup>;
const KVUA_LINE = "1px solid rgba(0,0,0,0.45)";

// "רווחת התלמיד" holds fixed and flexible money together, and the Ministry's files don't
// say which plans are on the fixed part — so its plans aren't listed.
const KVUA_WELFARE_NOTE = "לצערנו במבנה הקבצים הנוכחי של משרד החינוך, לא ניתן לקבוע מהן התוכניות שמרכיבות את התקציב הקבוע בסל רווחת התלמיד אלא רק את סכום התקציב הקבוע שתוכנן.";
const isKvuaWelfareRow = row => row.sal === "רווחת התלמיד" && !row.tatsub;

// "הפרש" of a plan = planned but not yet reported: red, with a minus sign (0 stays plain;
// reported beyond the plan shows a plus).
function KvuaGap({ value }) {
  if (value == null) return "—";
  if (Math.abs(value) < 0.5) return <span className="text-slate-800">0</span>;
  return (
    <span dir="ltr" className="inline-block" style={{ color: value > 0 ? "#dc2626" : "#1e293b" }}>
      {value > 0 ? "-" : "+"}{fmtNum(Math.abs(value))}
    </span>
  );
}

// The plans that make up one "תקציב קבוע" row (row.plans, built by backend/kvua_plans.py).
function KvuaPlansPanel({ id, row, fixedTotals }) {
  const plans = row.plans || [];
  const hasDivuach = plans.some(p => p.divuach != null);
  const totals = plans.reduce((t, p) => ({
    tikhnun: t.tikhnun + (p.tikhnun ?? 0),
    divuach: t.divuach + (p.divuach ?? 0),
    hefresh: t.hefresh + (p.hefresh ?? 0),
  }), { tikhnun: 0, divuach: 0, hefresh: 0 });
  // Checks saved before the office list existed have only plans_office_total.
  const officePlans = Array.isArray(row.office_plans) ? row.office_plans : null;
  const officeTotal = (officePlans || []).reduce((s, p) => s + (p.tikhnun ?? 0), 0);
  const officeOnly = plans.length === 0 && row.plans_office_total > 0;
  const notes = [];
  if (!officePlans && plans.length > 0 && row.plans_office_total > 0) {
    notes.push(`עוד ${fmtNum(row.plans_office_total)} ₪ תוכננו בתת-סל זה במענים משרדיים שבית הספר לא מדווח עליהם, ולכן אינם מוצגים.`);
  }
  if ((row.plans_total ?? 0) > (row.kvua ?? 0) + 1) {
    notes.push("בסל זה התקציב הקבוע והגמיש משותפים — מוצגות כל התוכניות של הסל, ולכן הסכום שלהן גבוה מהתקציב הקבוע.");
  }
  if (isKvuaWelfareRow(row)) {
    return (
      <div id={id} className="bg-slate-50 px-4 py-3" dir="rtl">
        <p className="text-xs text-slate-700 text-right py-2">{KVUA_WELFARE_NOTE}</p>
      </div>
    );
  }
  const cell = { padding: "8px 12px", borderTop: KVUA_LINE };
  const codeCell = { padding: "8px 6px", textAlign: "center", wordBreak: "break-word", borderTop: KVUA_LINE };
  const bold = { ...cell, fontWeight: 700 };
  const tableBox = { border: "1px solid #000", background: KVUA_PANEL_BG };
  // The office table spans only קוד…תכנון of the grid, so its columns sit under the same ones above.
  const officeShare = KVUA_COLS.slice(0, 4).reduce((s, w) => s + w, 0);
  const officeCols = [KVUA_COLS[0] + KVUA_COLS[1], KVUA_COLS[2], KVUA_COLS[3]].map(w => (w / officeShare) * 100);
  return (
    <div id={id} className="bg-slate-50 px-4 py-3" dir="rtl">
      {plans.length === 0 ? (
        (officePlans?.length > 0) ? null : (
          <p className="text-xs text-slate-700 text-right py-2">
            {officeOnly ? "מענה משרדי, אין צורך בדיווח." : "אין בתת-סל זה תוכניות שבית הספר מדווח עליהן."}
          </p>
        )
      ) : (
        <>
        {officePlans && <h4 className="text-xs text-slate-800 text-right mb-2" style={{ fontWeight: 700 }}>מענים חייבים בדיווח</h4>}
        <div className="overflow-x-auto rounded-lg" style={tableBox}>
          <table className="w-full text-xs border-collapse" dir="rtl" style={{ tableLayout: "fixed" }}>
            {kvuaColGroup(KVUA_COLS)}
            <thead>
              <tr>
                {["קוד", "שם מענה", "מספר מענה", "תכנון", "דיווח", "הפרש", "אחוז דיווח"].map((h, hi) => (
                  <th key={h} scope="col" className="text-right text-slate-800"
                    style={{ fontWeight: 700, ...(hi === 0 ? { padding: "8px 6px", textAlign: "center" } : { padding: "8px 12px" }) }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {plans.map((p, pi) => {
                const split = p.split;
                // Newer checks carry the fixed / flexible parts; older ones are worked out from the rows.
                const fixedAll = split ? (split.fixed_total ?? fixedTotals[kvuaPlanIdent(row, p)] ?? p.tikhnun ?? 0) : 0;
                const fixedOther = Math.max(0, fixedAll - (p.tikhnun ?? 0));
                const flexible = split ? (split.flexible_total ?? Math.max(0, (split.plan_total ?? 0) - fixedAll)) : 0;
                const hasOther = fixedOther > 0.5;
                const whole = split?.plan_divuach;
                // Reports fill the plan's fixed part first, up to its planned amount; the rest is flexible.
                const fixedReported = whole == null ? null : (flexible > 0.5 ? Math.min(whole, fixedAll) : whole);
                const flexReported = whole == null ? 0 : Math.max(0, whole - fixedReported);
                return (
                <tr key={`${p.mispnum}|${p.rcode}|${p.name}|${pi}`}>
                  <td className="text-slate-800" style={codeCell}>{p.rcode}</td>
                  <td className="text-right text-slate-800" style={cell}>
                    <span className="block" style={{ wordBreak: "break-word", whiteSpace: "normal" }}>{p.name}</span>
                  </td>
                  <td className="text-right text-slate-800" style={{ ...cell, wordBreak: "break-word" }}>{p.mispnum}</td>
                  <td className="text-right text-slate-800 tabular-nums whitespace-nowrap" style={cell}>
                    {fmtNum(p.tikhnun)}
                    {split && (
                      <KvuaInfoTip label="פירוט תכנון המענה" lines={[
                        ["סכום המענה הכולל", split.plan_total],
                        [hasOther ? "תקציב קבוע — תת-סל זה" : "תקציב קבוע", p.tikhnun],
                        ...(hasOther ? [["תקציב קבוע — סלים אחרים", fixedOther]] : []),
                        ...(flexible > 0.5 ? [["תקציב גמיש", flexible]] : []),
                      ]} />
                    )}
                  </td>
                  <td className="text-right text-slate-800 tabular-nums whitespace-nowrap" style={cell}>
                    {p.divuach == null ? "—" : fmtNum(p.divuach)}
                    {split && whole != null && p.divuach != null && (
                      <KvuaInfoTip label="פירוט הדיווח על המענה" lines={[
                        ["דיווח כללי למענה", whole],
                        ...(hasOther
                          ? [["מתוכו לתקציב הקבוע — תת-סל זה", p.divuach], ["מתוכו לתקציב הקבוע — סלים אחרים", Math.max(0, fixedReported - p.divuach)]]
                          : [["מתוכו לתקציב הקבוע", p.divuach]]),
                        ...(flexReported > 0.5 ? [["מתוכו לתקציב הגמיש", flexReported]] : []),
                      ]} />
                    )}
                  </td>
                  <td className="text-right tabular-nums" style={cell}><KvuaGap value={p.hefresh} /></td>
                  <td className="text-right text-slate-800 tabular-nums" style={cell}>{p.pct == null ? "—" : fmtPct(p.pct, 2)}</td>
                </tr>
                );
              })}
              <tr>
                <td colSpan={3} className="text-right" style={bold}>סה"כ</td>
                <td className="text-right tabular-nums" style={bold}>{fmtNum(totals.tikhnun)}</td>
                <td className="text-right tabular-nums" style={bold}>{hasDivuach ? fmtNum(totals.divuach) : "—"}</td>
                <td className="text-right tabular-nums" style={bold}><KvuaGap value={hasDivuach ? totals.hefresh : null} /></td>
                <td className="text-right tabular-nums" style={bold}>
                  {hasDivuach && totals.tikhnun > 0 ? fmtPct(totals.divuach / totals.tikhnun, 2) : "—"}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        </>
      )}
      {!hasDivuach && plans.length > 0 && (
        <p className="text-xs text-slate-600 text-right mt-2">לא הועלה קובץ דיווח ביצוע — מוצג התכנון בלבד.</p>
      )}
      {officePlans?.length > 0 && (
        <>
          <h4 className={`text-xs text-slate-800 text-right mb-2${plans.length > 0 ? " mt-8" : ""}`} style={{ fontWeight: 700 }}>
            מענים משרדיים שאינם חייבים בדיווח
          </h4>
          <div className="overflow-x-auto rounded-lg" style={{ ...tableBox, width: `${officeShare}%` }}>
            <table className="w-full text-xs border-collapse" dir="rtl" style={{ tableLayout: "fixed" }}>
              {kvuaColGroup(officeCols)}
              <thead>
                <tr>
                  {["שם מענה", "מספר מענה", "תכנון"].map(h => (
                    <th key={h} scope="col" className="text-right text-slate-800"
                      style={{ fontWeight: 700, padding: "8px 12px" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {officePlans.map((p, pi) => (
                  <tr key={`${p.name}|${p.mispnum}|${pi}`}>
                    <td className="text-right text-slate-800" style={cell}>
                      <span className="block" style={{ wordBreak: "break-word", whiteSpace: "normal" }}>{p.name}</span>
                    </td>
                    <td className="text-right text-slate-800" style={{ ...cell, wordBreak: "break-word" }}>{p.mispnum}</td>
                    <td className="text-right text-slate-800 tabular-nums whitespace-nowrap" style={cell}>
                      {fmtNum(p.tikhnun)}
                      {p.split && (() => {
                        const fixedOther = Math.max(0, (p.split.fixed_total ?? 0) - (p.tikhnun ?? 0));
                        const hasOther = fixedOther > 0.5;
                        return (
                          <KvuaInfoTip label="פירוט תכנון המענה" lines={[
                            ["סכום המענה הכולל", p.split.plan_total],
                            [hasOther ? "תקציב קבוע — תת-סל זה" : "תקציב קבוע", p.tikhnun],
                            ...(hasOther ? [["תקציב קבוע — סלים אחרים", fixedOther]] : []),
                            ...((p.split.flexible_total ?? 0) > 0.5 ? [["תקציב גמיש", p.split.flexible_total]] : []),
                          ]} />
                        );
                      })()}
                    </td>
                  </tr>
                ))}
                <tr>
                  <td colSpan={2} className="text-right" style={bold}>סה"כ</td>
                  <td className="text-right tabular-nums" style={bold}>{fmtNum(officeTotal)}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </>
      )}
      {notes.map(n => <p key={n} className="text-xs text-slate-600 text-right mt-2">{n}</p>)}
    </div>
  );
}

// ⓘ with a small two-column table (title on the right, amount on the left). Drawn in a
// portal above the page, so no scroll box or card around the cell can clip it.
function KvuaInfoTip({ label, lines, caption }) {
  const ref = useRef(null);
  const [pos, setPos] = useState(null);
  const tipId = useId();
  function show() {
    const r = ref.current?.getBoundingClientRect();
    // Above the ⓘ; below it when there is no room above (top of the window).
    if (r) setPos({ left: r.left + r.width / 2, ...(r.top < 140 ? { below: r.bottom } : { above: r.top }) });
  }
  const hide = () => setPos(null);
  // Fixed position is taken once, so scrolling while it is open would leave it behind.
  useEffect(() => {
    if (!pos) return undefined;
    window.addEventListener("scroll", hide, true);
    return () => window.removeEventListener("scroll", hide, true);
  }, [pos]);
  return (
    <span className="inline-block align-middle" style={{ marginInlineStart: "4px" }}>
      <span ref={ref} tabIndex={0} role="img" aria-label={label} aria-describedby={pos ? tipId : undefined}
        onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide}
        onKeyDown={e => { if (e.key === "Escape") hide(); }}
        onClick={e => e.stopPropagation()}
        className="inline-flex items-center justify-center rounded-full text-blue-600 cursor-help"
        style={{ width: "14px", height: "14px", fontSize: "10px", border: "1px solid #93c5fd", fontWeight: 700, background: "white" }}>i</span>
      {pos && createPortal(
        <div id={tipId} role="tooltip" dir="rtl"
          className="pointer-events-none bg-slate-800 text-white rounded-md px-3 py-2 shadow-lg"
          style={{ position: "fixed", left: pos.left,
                   ...(pos.below != null
                     ? { top: pos.below + 8, transform: "translateX(-50%)" }
                     : { top: pos.above - 8, transform: "translate(-50%, -100%)" }),
                   zIndex: 1000, fontSize: "11px", lineHeight: 1.5, minWidth: "210px" }}>
          <table style={{ borderCollapse: "collapse", width: "100%" }}>
            <tbody>
              {lines.map(([title, amount]) => (
                <tr key={title}>
                  <td style={{ textAlign: "right", paddingInlineEnd: "16px", whiteSpace: "nowrap" }}>{title}:</td>
                  <td style={{ textAlign: "left", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums", fontWeight: 700 }}>{fmtNum(amount)} ₪</td>
                </tr>
              ))}
            </tbody>
          </table>
          {caption && <div style={{ marginTop: "4px", color: "#cbd5e1", whiteSpace: "normal", maxWidth: "240px" }}>{caption}</div>}
        </div>,
        document.body,
      )}
    </span>
  );
}

function PartialTab({ tikhnun, activeBudgetName: propName, setActiveBudgetName: propSetter, schoolId, division = "main", currentUser }) {
  const [updatesByRowKey, setUpdatesByRowKey] = useState({});
  const [openRowKey, setOpenRowKey] = useState(null);
  const [localName, setLocalName] = useState(null);
  const activeBudgetName = propName !== undefined ? propName : localName;
  const setActiveBudgetName = propSetter !== undefined ? propSetter : setLocalName;

  const allRows = tikhnun?.partial_rows ?? [];
  const budgets = tikhnun?.budgets;
  const isMultiBudget = budgets && budgets.length > 1;
  const selectedBudget = isMultiBudget
    ? (budgets.find(b => b.name === activeBudgetName)?.name ?? budgets[0]?.name)
    : null;
  const rows = selectedBudget ? allRows.filter(r => r.budget === selectedBudget) : allRows;
  const totalHefresh = rows.reduce((s, r) => s + (r.hefresh ?? 0), 0);
  const balanceOverview = selectedBudget
    ? budgets.find(b => b.name === selectedBudget)?.overview
    : (budgets?.length === 1 ? budgets[0].overview : tikhnun?.overview);
  const balance = tikhnun?.has_doch && balanceOverview
    ? partialBalance({
        sumChayav: balanceOverview.sum_chayav, sumDivuach: balanceOverview.sum_divuach,
        missing: totalHefresh, overview: balanceOverview,
      })
    : null;

  useEffect(() => {
    if (!schoolId || rows.length === 0) { setUpdatesByRowKey({}); return; }
    const rowKeys = rows.map(r => r.key).filter(Boolean);
    if (!rowKeys.length) return;
    let cancelled = false;
    axios.post(`/schools/${schoolId}/partial-updates/batch`, {
      division, budget_name: selectedBudget || null, row_keys: rowKeys,
    }).then(({ data }) => { if (!cancelled) setUpdatesByRowKey(data || {}); })
      .catch(() => { if (!cancelled) setUpdatesByRowKey({}); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [schoolId, division, selectedBudget, rows.length]);

  function handleUpdatesChange(rowKey, newGroups) {
    setUpdatesByRowKey(prev => ({ ...prev, [rowKey]: newGroups }));
  }

  if (!tikhnun) return <NoTikhnunNotice />;

  const pillsEl = isMultiBudget && setActiveBudgetName ? (
    <div className="flex gap-2 flex-wrap" dir="rtl">
      {budgets.map((b, i) => (
        <button
          key={i}
          onClick={() => setActiveBudgetName(b.name)}
          style={{
            fontWeight: selectedBudget === b.name ? 700 : 500,
            fontSize: "12px",
            padding: "4px 14px",
            borderRadius: "20px",
            border: `1.5px solid ${selectedBudget === b.name ? "#0070F3" : "#e2e8f0"}`,
            background: selectedBudget === b.name ? "#0070F3" : "transparent",
            color: selectedBudget === b.name ? "white" : "#64748b",
            cursor: "pointer",
            transition: "all 0.15s",
          }}
        >
          {b.name}
        </button>
      ))}
    </div>
  ) : null;

  if (!tikhnun.has_doch) {
    return (
      <div className="flex flex-col gap-3">
        {pillsEl}
        <div className="glass-card-dark rounded-2xl overflow-hidden">
          <div className="flex items-center justify-center gap-2 py-12">
            <span className="text-sm font-700 text-amber-700" style={{ fontWeight: 700 }}>
              לא הועלה קובץ דיווח ביצוע — לא ניתן לחשב את הסכום שטרם דווח
            </span>
          </div>
        </div>
      </div>
    );
  }

  if (rows.length === 0) {
    return (
      <div className="flex flex-col gap-3">
        {pillsEl}
        <div className="glass-card-dark rounded-2xl overflow-hidden">
          <div className="flex items-center justify-center gap-2 py-12">
            <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
              <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
              <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
            </svg>
            <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>כל התוכניות דווחו במלואן</span>
          </div>
          {balance && (
            <div className="flex items-center justify-center gap-1 pb-6 text-xs" dir="rtl">
              <span className="text-slate-500">סכום שטרם דווח:</span>
              <PartialAmount text="0 ₪" balance={balance} />
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {pillsEl}
    <div className="glass-card-dark rounded-2xl overflow-hidden">
      <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-slate-100">
        <h3 className="text-sm font-700 text-slate-700 text-right" style={{ fontWeight: 700 }}>תוכניות שטרם דווחו במלואן</h3>
        <div className="flex items-center gap-3">
          <span className="flex items-center gap-1 text-xs tabular-nums font-700" style={{ fontWeight: 700, color: "#1e293b" }}>
            <span className="text-slate-400" style={{ fontWeight: 400 }}>סכום שטרם דווח:</span>
            <PartialAmount text={`${Math.abs(Math.round(totalHefresh)).toLocaleString("he-IL")} ₪`} balance={balance} />
          </span>
          <span className="inline-flex items-center gap-1 px-3 py-1 rounded-full text-xs font-700"
            style={{ fontWeight: 700, background: "#fee2e2", color: "#dc2626" }}>
            {rows.length} רשומות
          </span>
        </div>
      </div>
      <div className="table-scroll">
        <table className="w-full text-sm border-collapse" dir="rtl">
          <thead>
            <tr>
              {["קוד", "שם מענה", "מספר מענה", "תכנון", "דיווח", "הפרש", "אחוז דיווח", "עדכונים"].map((h, hi) => (
                <th key={h} scope="col" className="text-right text-white text-xs font-700 whitespace-nowrap sticky top-0 z-10"
                  style={{
                    fontWeight: 700,
                    background: "linear-gradient(135deg, #0c237d 0%, #091a60 100%)",
                    ...(hi === 0 ? { ...CODE_COL_STYLE, padding: "12px 6px" } : { padding: "12px 16px" }),
                  }}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => {
              const rowGroups = (row.key && updatesByRowKey[row.key]) || [];
              const latest = latestSegmentOf(rowGroups);
              return (
              <tr key={`${row.key ?? ""}|${row.rcode ?? ""}|${i}`} className="border-t border-slate-100" style={{ background: i % 2 === 0 ? "white" : "rgba(248,250,252,0.7)" }}>
                <td className="text-right text-slate-700 text-xs"
                  style={{ ...CODE_COL_STYLE, padding: "10px 6px" }}>{row.rcode}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs">
                  <span className="block" style={{ wordBreak: "break-word", whiteSpace: "normal" }}>{row.name}</span>
                </td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs">{row.mispnum}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(row.tikhnun)}</td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(row.divuach)}</td>
                <td className="px-4 py-2.5 text-right text-xs font-700 tabular-nums"
                  style={{ fontWeight: 700, color: row.hefresh < 0 ? "#dc2626" : "#1e293b" }}>
                  {fmtNum(row.hefresh)}
                </td>
                <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">
                  {fmtPct(row.pct, 2)}
                </td>
                <td className="px-4 py-2.5 text-right text-xs" style={{ maxWidth: "180px" }}>
                  {row.key && schoolId ? (
                    latest ? (
                      <button type="button" onClick={() => setOpenRowKey(row.key)}
                        className="text-right w-full text-slate-600 hover:text-blue-600"
                        style={{ background: "none", border: "none", cursor: "pointer", padding: 0 }}>
                        <span className="block" style={{
                          overflow: "hidden", textOverflow: "ellipsis", display: "-webkit-box",
                          WebkitLineClamp: 2, WebkitBoxOrient: "vertical", whiteSpace: "normal", wordBreak: "break-word",
                        }}>
                          {latest.content}
                        </span>
                        <span className="block text-slate-400" style={{ fontSize: "10px" }}>{formatShortDate(latest.created_at)}</span>
                      </button>
                    ) : (
                      <button type="button" onClick={() => setOpenRowKey(row.key)}
                        className="text-blue-600 hover:underline" style={{ background: "none", border: "none", cursor: "pointer", padding: 0 }}>
                        + הוסף עדכון
                      </button>
                    )
                  ) : null}
                </td>
              </tr>
              );
            })}
            <tr style={{ background: "#E8EDF5" }}>
              <td className="px-4 py-2.5 text-right text-sm font-700" style={{ fontWeight: 700 }} colSpan={5}>סה"כ הפרש לטיפול</td>
              <td className="px-4 py-2.5 text-right text-sm font-700 tabular-nums" style={{ fontWeight: 700 }}>
                {fmtNum(totalHefresh)}
              </td>
              <td />
              <td />
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    {openRowKey && (() => {
      const openRow = rows.find(r => r.key === openRowKey);
      if (!openRow) return null;
      return (
        <PartialRowUpdatesModal
          schoolId={schoolId}
          division={division}
          budgetName={selectedBudget || null}
          rowKey={openRowKey}
          rowLabel={`${openRow.rcode} — ${openRow.name}`}
          currentUser={currentUser}
          groups={updatesByRowKey[openRowKey] || []}
          onChange={handleUpdatesChange}
          onClose={() => setOpenRowKey(null)}
        />
      );
    })()}
    </div>
  );
}

function latestSegmentOf(groups) {
  let latest = null;
  for (const g of (groups || [])) {
    for (const seg of g.segments) {
      if (!latest || new Date(seg.created_at) > new Date(latest.created_at)) latest = seg;
    }
  }
  return latest;
}

function formatShortDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit", year: "2-digit" });
}

function YozmaSupplierBreakdown({ breakdown, title = "פירוט ספקים שדווחו — לפי יוזמה", showTitle = true }) {
  const [openSuppliers, setOpenSuppliers] = useState(new Set());
  function toggleSup(key) {
    setOpenSuppliers(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });
  }
  if (!breakdown || breakdown.length === 0) return null;
  const isSingle = breakdown.length === 1;
  return (
    <div className="flex flex-col gap-4">
      {showTitle && (
        <h3 className="text-sm px-1 text-center mt-12" style={{ fontWeight: 700, color: "#475569" }}>{title}</h3>
      )}
      <div style={{ display: "grid", gridTemplateColumns: isSingle ? "1fr" : "1fr 1fr", gap: "0" }}>
      {breakdown.map((item, idx) => (
        <div key={`${item.plan_number}-${item.code}`} className="glass-card-dark overflow-hidden"
          style={{
            borderRadius: 0,
            borderRight: !isSingle && idx % 2 === 0 ? "1px solid #e2e8f0" : "none",
            borderBottom: "1px solid #e2e8f0",
          }}>
          <div className="px-5 py-3 flex justify-between items-center" dir="rtl"
            style={{ background: "linear-gradient(135deg, #0c237d 0%, #091a60 100%)" }}>
            <div className="flex flex-col gap-0.5">
              <span className="text-sm text-white" style={{ fontWeight: 700 }}>
                קוד {item.code} — {item.initiative_name}
              </span>
              {item.plan_number && (
                <span className="text-xs" style={{ color: "rgba(255,255,255,0.6)" }}>מענה {item.plan_number}</span>
              )}
            </div>
            <span className="text-sm tabular-nums text-white">{fmtNum(item.total_amount)} ₪</span>
          </div>
          {item.suppliers.filter(sup => !isPlaceholderSupplier(sup)).map(sup => {
            const supKey = `${item.plan_number}-${item.code}-${sup.supplier_number}`;
            const isOpen = openSuppliers.has(supKey);
            return (
              <div key={supKey} className="border-t border-slate-100">
                <button
                  className="w-full flex items-center justify-between px-5 py-3 hover:bg-slate-50 transition-colors"
                  dir="rtl" onClick={() => toggleSup(supKey)}
                  aria-expanded={isOpen} aria-controls={`supd-${supKey}`}
                  aria-label={`${sup.supplier_name} — ${fmtNum(sup.total_amount)} ₪`}
                >
                  <div className="flex items-center gap-3">
                    <span className="text-xs text-slate-400 tabular-nums">{sup.supplier_number}</span>
                    <span className="text-sm text-slate-700">{sup.supplier_name}</span>
                  </div>
                  <div className="flex items-center gap-3">
                    <span className="text-sm tabular-nums" style={{ color: "#1e293b" }}>{fmtNum(sup.total_amount)} ₪</span>
                    <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none"
                      style={{ transform: isOpen ? "rotate(180deg)" : "rotate(0deg)", transition: "transform 0.2s", flexShrink: 0 }}>
                      <path d="M4 6l4 4 4-4" stroke="#94a3b8" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
                    </svg>
                  </div>
                </button>
                {isOpen && (
                  <div id={`supd-${supKey}`} className="bg-slate-50 border-t border-slate-100">
                    <div className="table-scroll">
                      <table className="w-full text-xs border-collapse" dir="rtl">
                        <thead>
                          <tr>
                            {["תאריך", "מספר אסמכתא", "תיאור", "סכום"].map(h => (
                              <th key={h} scope="col" className="text-right px-4 py-2 text-slate-500 border-b border-slate-200 whitespace-nowrap"
                                style={{ fontWeight: 700, background: "#f8fafc" }}>{h}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {sup.transactions.map((txn, ti) => (
                            <tr key={ti} style={{ background: ti % 2 === 0 ? "white" : "rgba(248,250,252,0.7)" }}>
                              <td className="px-4 py-2 text-right tabular-nums text-slate-600 whitespace-nowrap">{txn.date}</td>
                              <td className="px-4 py-2 text-right tabular-nums text-slate-600">{txn.invoice}</td>
                              <td className="px-4 py-2 text-right text-slate-600">{txn.description}</td>
                              <td className="px-4 py-2 text-right tabular-nums text-slate-700" style={{ fontWeight: 700 }}>{fmtNum(txn.amount)} ₪</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ))}
      </div>
    </div>
  );
}

function YozmaTab({ tikhnun, multiplier, autoSwitch, schoolId, academicYear, divisionType, onToggleMultiplier, activeBudgetName: propName, setActiveBudgetName: propSetter, onEffectiveMultiplierChange }) {
  const budgetsWithYozma = (tikhnun?.budgets || []).filter(b => b.yozma_03);
  const hasBudgetPills = budgetsWithYozma.length > 1;

  const [localActiveBudget, setLocalActiveBudget] = useState(null);
  const [budgetMultipliers, setBudgetMultipliers] = useState({});
  const [budgetTargetYears, setBudgetTargetYears] = useState({});
  const [pendingDialogBudget, setPendingDialogBudget] = useState(null);
  const [budgetsResolving, setBudgetsResolving] = useState(hasBudgetPills);

  // For multi-budget schools, resolve each budget's incentive-model answer from the
  // backend (יעדים data / a previously saved answer) before falling back to the
  // per-budget prompt — mirrors the top-level YozmaDialog/YozmaDualDialog flow.
  useEffect(() => {
    if (!hasBudgetPills) {
      setBudgetsResolving(false);
      return;
    }
    if (!schoolId || !academicYear || !divisionType) {
      // No school/year context (e.g. the standalone /check flow) — no persistence possible,
      // fall back to prompting for the first budget every time, as before this feature existed.
      setBudgetsResolving(false);
      setPendingDialogBudget(budgetsWithYozma[0]?.name ?? null);
      return;
    }
    let cancelled = false;
    (async () => {
      setBudgetsResolving(true);
      const results = await Promise.all(budgetsWithYozma.map(async b => {
        try {
          const { data } = await axios.get(`/schools/${schoolId}/incentive-model`, {
            params: { division_type: divisionType, budget_name: b.name, academic_year: academicYear },
          });
          return { name: b.name, data };
        } catch {
          return { name: b.name, data: { resolved: false, needs_prompt: true, target_year: null } };
        }
      }));
      if (cancelled) return;
      const mults = {};
      const targetYears = {};
      let firstUnresolved = null;
      for (const { name, data } of results) {
        if (data.resolved) {
          mults[name] = data.pct === 40 ? "04" : "03";
        } else {
          targetYears[name] = data.target_year;
          if (!firstUnresolved) firstUnresolved = name;
        }
      }
      // Replace, never merge: another check's (division's) answers must not carry over, and no
      // answer can be given meanwhile (the tab shows "בודק נתוני יעדים..." while resolving).
      setBudgetMultipliers(mults);
      setBudgetTargetYears(targetYears);
      setPendingDialogBudget(firstUnresolved);
      setBudgetsResolving(false);
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasBudgetPills, schoolId, academicYear, divisionType, tikhnun]);

  if (!tikhnun) return <NoTikhnunNotice />;

  const PILL_STYLE = (active) => ({
    fontWeight: active ? 700 : 500,
    fontSize: "12px",
    padding: "4px 14px",
    borderRadius: "20px",
    border: `1.5px solid ${active ? "#0070F3" : "#e2e8f0"}`,
    background: active ? "#0070F3" : "transparent",
    color: active ? "white" : "#64748b",
    cursor: "pointer",
    transition: "all 0.15s",
  });

  const handlePillClick = (name) => {
    if (!budgetMultipliers[name]) setPendingDialogBudget(name);
    else {
      setLocalActiveBudget(name);
      propSetter?.(name);
    }
  };

  const handlePerBudgetAnswer = (answer, budgetName) => {
    const bObj = budgetsWithYozma.find(b => b.name === budgetName);
    const mult = answer === "yes" ? "04" : (bObj?.yozma_03?.is_negative ? "04" : "03");
    setBudgetMultipliers(prev => ({ ...prev, [budgetName]: mult }));
    setLocalActiveBudget(budgetName);
    propSetter?.(budgetName);
    setPendingDialogBudget(null);
    if (schoolId && academicYear && divisionType) {
      axios.patch(`/schools/${schoolId}/incentive-model`, {
        division_type: divisionType,
        budget_name: budgetName,
        academic_year: academicYear,
        met: answer === "yes",
      }).catch(() => {});
    }
  };

  const handleTogglePct = (budgetName, currentMult) => {
    const newMult = currentMult === "04" ? "03" : "04";
    setBudgetMultipliers(prev => ({ ...prev, [budgetName]: newMult }));
    if (schoolId && academicYear && divisionType) {
      axios.patch(`/schools/${schoolId}/incentive-model`, {
        division_type: divisionType,
        budget_name: budgetName,
        academic_year: academicYear,
        met: newMult === "04",
      }).catch(() => {});
    }
  };

  // Trust the shared cross-tab selection directly (same "honor prop if valid for my
  // own budget subset, else fall back to my own first" pattern every other tab uses) —
  // whether or not its incentive-model answer happens to be resolved yet. This never
  // auto-opens the yes/no dialog: that's only triggered by the mount effect above (for
  // the first genuinely-unresolved budget) or by an explicit pill click in THIS tab
  // (handlePillClick/handlePerBudgetAnswer) — effectiveBudget plays no part in it.
  // budgetMultipliers[effectiveBudget] below already safely defaults to "03" when
  // unresolved, so there's nothing to guard against here.
  const rawActiveBudget = propName !== undefined ? propName : localActiveBudget;
  const effectiveBudget = hasBudgetPills
    ? (budgetsWithYozma.some(b => b.name === rawActiveBudget) ? rawActiveBudget : budgetsWithYozma[0]?.name ?? null)
    : null;
  let yozmaData;
  let flexibleRemaining;
  let breakdownData = null;
  if (hasBudgetPills && effectiveBudget) {
    const effMult = budgetMultipliers[effectiveBudget] ?? "03";
    const bObj = budgetsWithYozma.find(b => b.name === effectiveBudget);
    yozmaData = bObj?.[`yozma_${effMult}`] ?? bObj?.yozma_03 ?? {};
    flexibleRemaining = bObj?.overview?.flexible_remaining ?? tikhnun.overview?.flexible_remaining;
    breakdownData = bObj?.yozma_breakdown ?? null;
  } else {
    const yozmaKey = multiplier === "04" ? "yozma_04" : "yozma_03";
    yozmaData = tikhnun[yozmaKey] ?? tikhnun.yozma_03 ?? {};
    flexibleRemaining = tikhnun.overview?.flexible_remaining;
    breakdownData = tikhnun.budgets?.[0]?.yozma_breakdown ?? null;
  }

  const hefreshTotal = yozmaData?.hefresh ?? 0;

  // Surface the RESOLVED per-budget multiplier (30%/40%) to the shared download bar —
  // without this, a download used the single global yozmaMultiplier state (meant only
  // for single-budget schools), which is never updated by this tab's own per-budget
  // toggle/dialog flow, so a multi-budget download could silently use the wrong % for
  // whichever budget was selected.
  useEffect(() => {
    if (hasBudgetPills && effectiveBudget) {
      // null = not answered yet: the download bar then asks before downloading יוזמות.
      onEffectiveMultiplierChange?.(budgetMultipliers[effectiveBudget] ?? null);
    }
  }, [hasBudgetPills, effectiveBudget, budgetMultipliers, onEffectiveMultiplierChange]);

  const currentPctDisplay = hasBudgetPills && effectiveBudget
    ? ((budgetMultipliers[effectiveBudget] ?? "03") === "04" ? 40 : 30)
    : (multiplier === "04" ? 40 : 30);

  const handleHeaderTogglePct = () => {
    if (hasBudgetPills && effectiveBudget) {
      handleTogglePct(effectiveBudget, budgetMultipliers[effectiveBudget] ?? "03");
    } else if (onToggleMultiplier) {
      onToggleMultiplier(multiplier === "04" ? "03" : "04");
    }
  };

  return (
    <div className="flex flex-col gap-4">
      {autoSwitch && !hasBudgetPills && (
        <div
          className="rounded-xl px-4 py-3 text-sm text-right"
          style={{ background: "rgba(251,191,36,0.12)", border: "1px solid rgba(251,191,36,0.4)", color: "#92400e" }}
        >
          <strong>שים לב!</strong> לפי נתוני הקובץ בית הספר כן עמד במודל התמרוץ ולכן חישוב הנתונים בוצע בהתאם.
        </div>
      )}

      {hasBudgetPills && (
        <div className="flex gap-2 flex-wrap" dir="rtl">
          {budgetsWithYozma.map(b => (
            <button
              key={b.name}
              onClick={() => handlePillClick(b.name)}
              aria-pressed={effectiveBudget === b.name}
              style={PILL_STYLE(effectiveBudget === b.name)}
            >
              {b.name}
              {budgetMultipliers[b.name] && (
                <span style={{ marginRight: "4px", fontSize: "11px", opacity: 0.6 }}>
                  {budgetMultipliers[b.name] === "04" ? "40%" : "30%"}
                </span>
              )}
            </button>
          ))}
        </div>
      )}

      {budgetsResolving ? (
        <div className="text-sm text-slate-500 text-right" dir="rtl">בודק נתוני יעדים...</div>
      ) : pendingDialogBudget ? (
        <div className="bg-yellow-50 border border-yellow-200 rounded-2xl p-4 text-right" dir="rtl">
          <p className="text-sm font-medium mb-3">
            {budgetTargetYears[pendingDialogBudget]
              ? `האם המוסד עמד במודל התמרוץ ${budgetTargetYears[pendingDialogBudget]} עבור תקציב `
              : "האם המוסד עמד במודל התמרוץ בשנת הלימודים הקודמת עבור תקציב "}
            <strong>{pendingDialogBudget}</strong>?
          </p>
          <div className="flex gap-2">
            <button
              onClick={() => handlePerBudgetAnswer("yes", pendingDialogBudget)}
              className="px-4 py-2 rounded-lg bg-green-600 text-white text-sm font-semibold hover:bg-green-700 transition-colors"
            >
              כן — עמד
            </button>
            <button
              onClick={() => handlePerBudgetAnswer("no", pendingDialogBudget)}
              className="px-4 py-2 rounded-lg bg-slate-200 text-slate-700 text-sm font-semibold hover:bg-slate-300 transition-colors"
            >
              לא
            </button>
          </div>
        </div>
      ) : (
        <>
          <SummaryBlock
            title={
              <>
                סיכום יוזמות{" - לפי "}
                <button
                  type="button"
                  onClick={handleHeaderTogglePct}
                  aria-label={`אחוז יוזמות נוכחי ${currentPctDisplay}%, לחץ להחלפה`}
                  style={{ color: "#0070F3", fontWeight: 800, cursor: "pointer", textDecoration: "underline", textDecorationStyle: "dotted", background: "none", border: "none", padding: 0, font: "inherit" }}
                >
                  {currentPctDisplay}%
                </button>
                {" מכלל התקציב"}
              </>
            }
            index={0}
          >
            <InfoGrid rows={[
              { label: "תקציב מקסימלי לתכנון יוזמות", value: fmtNum(yozmaData.max) },
              { label: "בתכנון",                        value: fmtNum(yozmaData.betikhnun) },
              { label: "הפרש",                          value: fmtNum(hefreshTotal),
                danger: hefreshTotal < 0, highlight: hefreshTotal >= 0 },
              { label: "תקציב גמיש פנוי",              value: fmtNum(flexibleRemaining) },
            ]} />
          </SummaryBlock>

          <div className="glass-card-dark rounded-2xl overflow-hidden">
            <div className="table-scroll">
              <table className="w-full text-sm border-collapse" dir="rtl">
                <thead>
                  <tr>
                    {["סעיף", "תקרה", "בתכנון", "משויך", "טרם שויך", "סכום זמין לתכנון בשקלול תקציב גמיש פנוי"].map(h => (
                      <th key={h} scope="col" className="text-right px-4 py-3 text-white text-xs font-700 whitespace-nowrap sticky top-0 z-10"
                        style={{ fontWeight: 700, background: "linear-gradient(135deg, #0c237d 0%, #091a60 100%)" }}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(yozmaData.detail ?? []).map((item, i) => {
                    const teremShuyakh = (item.betikhnun ?? 0) - (item.meshuyakh ?? 0);
                    return (
                    <tr key={i} className="border-t border-slate-100" style={{ background: i % 2 === 0 ? "white" : "rgba(248,250,252,0.7)" }}>
                      <td className="px-4 py-2.5 text-right text-slate-700 text-xs">{item.label}</td>
                      <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(item.cap)}</td>
                      <td className="px-4 py-2.5 text-right text-slate-700 text-xs tabular-nums">{fmtNum(item.betikhnun)}</td>
                      <td className="px-4 py-2.5 text-right text-slate-600 text-xs tabular-nums">{item.meshuyakh != null ? fmtNum(item.meshuyakh) : "—"}</td>
                      <td className="px-4 py-2.5 text-right text-xs tabular-nums"
                        style={{ color: teremShuyakh < 0 ? "#dc2626" : teremShuyakh > 0 ? "#0f172a" : "#64748b" }}>
                        {item.meshuyakh != null ? fmtNum(teremShuyakh) : "—"}
                      </td>
                      <td className="px-4 py-2.5 text-right text-xs font-700 tabular-nums"
                        style={{ fontWeight: 700, color: item.hefresh < 0 ? "#dc2626" : "#1e293b" }}>
                        {fmtNum(item.hefresh)}
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
          <YozmaSupplierBreakdown breakdown={breakdownData} />
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Nihul (ניהול ותפעול) tab
// ---------------------------------------------------------------------------

function NihulTab({ tikhnun, activeBudgetName: propName, setActiveBudgetName: propSetter }) {
  const budgetsWithNihul = (tikhnun?.budgets || []).filter(b => b.nihul_breakdown?.length > 0);
  const hasBudgetPills   = budgetsWithNihul.length > 1;
  const [localActiveBudget, setLocalActiveBudget] = useState(null);
  const activeBudget = propName !== undefined ? propName : localActiveBudget;
  const setActiveBudget = propSetter ?? setLocalActiveBudget;
  const effectiveBudget  = hasBudgetPills
    ? (budgetsWithNihul.some(b => b.name === activeBudget) ? activeBudget : budgetsWithNihul[0]?.name ?? null)
    : null;

  let breakdownData;
  let bObj;
  if (hasBudgetPills && effectiveBudget) {
    bObj = budgetsWithNihul.find(b => b.name === effectiveBudget);
    breakdownData = bObj?.nihul_breakdown ?? null;
  } else {
    bObj = tikhnun?.budgets?.[0];
    breakdownData = bObj?.nihul_breakdown ?? null;
  }

  if (!tikhnun || !breakdownData?.length) {
    return (
      <p className="text-center text-slate-500 py-10 text-sm" dir="rtl">
        אין נתוני ניהול ותפעול לבדיקה זו
      </p>
    );
  }

  const nihulSummary      = bObj?.nihul_summary ?? {};
  const flexibleRemaining = bObj?.overview?.flexible_remaining ?? tikhnun?.overview?.flexible_remaining;
  const hefreshTotal      = nihulSummary?.hefresh ?? 0;

  return (
    <div className="flex flex-col gap-4">
      {hasBudgetPills && (
        <div className="flex gap-2 flex-wrap" dir="rtl">
          {budgetsWithNihul.map(b => (
            <button
              key={b.name}
              onClick={() => setActiveBudget(b.name)}
              aria-pressed={effectiveBudget === b.name}
              style={PILL_STYLE(effectiveBudget === b.name)}
            >
              {b.name}
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-col md:flex-row gap-4" dir="rtl">
        <div className="flex-1 min-w-0">
          <SummaryBlock title="סיכום ניהול ותפעול" index={0}>
            <InfoGrid rows={[
              { label: "תקציב מקסימלי לתכנון ניהול ותפעול", value: fmtNum(nihulSummary.max) },
              { label: "בתכנון",                              value: fmtNum(nihulSummary.betikhnun) },
              { label: "הפרש",                                value: fmtNum(hefreshTotal),
                danger: hefreshTotal < 0, highlight: hefreshTotal >= 0 },
              { label: "תקציב גמיש פנוי",                    value: fmtNum(flexibleRemaining) },
            ]} />
          </SummaryBlock>
        </div>
        <div className="flex-1 min-w-0">
          <SummaryBlock title="פירוט ספקים - ניהול ותפעול" index={1}>
            <YozmaSupplierBreakdown breakdown={breakdownData} showTitle={false} />
          </SummaryBlock>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Hashva (comparison) tab content
// ---------------------------------------------------------------------------

function GefenFileCard({ file, stageOverride }) {
  return (
    <div className="flex flex-col gap-2">
      <InfoGrid rows={[
        { label: "שם קובץ",        value: file.filename },
        { label: "שלב",             value: resolveStageLabel(file.division, stageOverride) },
        { label: "אסמכתאות שזוהו", value: file.rows },
      ]} />
      {file.was_deduplicated && <p className="text-xs text-amber-600">כפילות שורות זוהתה בקובץ זה ונוטרלה אוטומטית</p>}
    </div>
  );
}

function GefenFilesDetail({ gefen_files, gefen_rows, gefen_merge_note, stageOverride }) {
  const hasMerge = gefen_files.length === 2 && gefen_merge_note;
  const { overlap, file0_rows, file1_rows } = gefen_merge_note ?? {};
  let mergeNote = null;
  if (hasMerge) {
    if (overlap === file1_rows) mergeNote = `כלל האסמכתאות ב-${gefen_files[1].filename} קיימות גם ב-${gefen_files[0].filename}.`;
    else if (overlap === file0_rows) mergeNote = `כלל האסמכתאות ב-${gefen_files[0].filename} קיימות גם ב-${gefen_files[1].filename}.`;
    else if (overlap > 0) mergeNote = `${overlap} שורות מופיעות בשני הקבצים (מתוך ${file0_rows + file1_rows} סה"כ).`;
  }
  const singleFileDedup = gefen_files.length === 1 && gefen_files[0]?.was_deduplicated;
  return (
    <div>
      {gefen_files.length === 2 ? (
        <div className="flex items-start gap-0">
          <div className="flex-1 px-2"><GefenFileCard file={gefen_files[0]} stageOverride={stageOverride} /></div>
          <div className="w-px self-stretch bg-slate-100 mx-3" />
          <div className="flex-1 px-2"><GefenFileCard file={gefen_files[1]} stageOverride={stageOverride} /></div>
        </div>
      ) : (
        <div className="px-2">{(gefen_files ?? []).map((f, i) => <GefenFileCard key={i} file={f} stageOverride={stageOverride} />)}</div>
      )}
      <div className="mt-4 pt-3 border-t border-slate-100 flex flex-col gap-1">
        {mergeNote && <p className="text-xs text-slate-500">{mergeNote}</p>}
        {singleFileDedup && <p className="text-xs text-slate-500">קובץ הגפן הכיל כפילות של כלל השורות — נוטרלה אוטומטית.</p>}
        <p className="text-sm font-700 text-slate-700" style={{ fontWeight: 700 }}>{`סה"כ ${gefen_rows} אסמכתאות ייחודיות`}</p>
      </div>
    </div>
  );
}

function HashvaTab({ result, activeBudgetName: propName, setActiveBudgetName: propSetter }) {
  const [localName, setLocalName] = useState(null);
  const activeBudgetName = propName !== undefined ? propName : localName;
  const setActiveBudgetName = propSetter ?? setLocalName;
  const { summary, gefen_only } = result;
  const perComboResults = result.per_combo_results;
  const perCombos = perComboResults ? Object.values(perComboResults) : null;

  if (gefen_only) {
    return (
      <div className="flex flex-col gap-4">
        <div className="anim-fade-up glass-card-dark rounded-2xl px-5 py-3.5 flex items-center justify-center">
          <span className="text-sm text-slate-500">
            בדיקה בוצעה עבור:{" "}
            <span className="font-700 text-slate-700" style={{ fontWeight: 700 }}>קובץ דיווח ביצוע בלבד</span>
          </span>
        </div>
        <GefenOnlyNotice title="קיים בתוכנת הכספים, לא משויך בגפן" index={1} />
        <GefenOnlyNotice title="משויך בגפן, לא קיים בתוכנת הכספים" index={2} />
        <SummaryBlock title="קבצי דיווח ביצוע" index={3}>
          <GefenFilesDetail gefen_files={summary.gefen_files ?? []} gefen_rows={summary.gefen_rows} gefen_merge_note={summary.gefen_merge_note} stageOverride={result.stage_override} />
        </SummaryBlock>
      </div>
    );
  }

  const { division, finance_rows_checked, finance_file } = summary;
  const softwareLabel = finance_file?.software ?? "תוכנת הכספים";
  const label    = resolveDivisionLabel(division, result.stage_override);
  const { filtered, knownTotal } = financeStageFilter(summary);
  const unknownCodes = unknownCodesOf(result);

  // Build pill list: prefer tikhnun plan budgets, fall back to per_combo keys. A download
  // with no budget picked uses the same first pill — mirrored by the backend's
  // _default_hashva_budget (analyze_router.py); keep the two in sync.
  const tikhnunBudgets = (
    result.tikhnun?.budgets ||
    result.tikhnun_tikkon?.budgets ||
    result.tikhnun_beinayim?.budgets ||
    []
  ).map(b => b.name);
  const pillBudgets = tikhnunBudgets.length > 0
    ? tikhnunBudgets
    : perCombos ? [...new Set(perCombos.map(c => c.budget))] : [];

  const hasPills = pillBudgets.length > 1 || (pillBudgets.length === 1 && perCombos);
  const effectiveBudget = hasPills
    ? (pillBudgets.includes(activeBudgetName) ? activeBudgetName : pillBudgets[0] ?? null)
    : null;
  const selectedCombos = (perCombos && effectiveBudget)
    ? perCombos.filter(c => c.budget === effectiveBudget)
    : perCombos ?? null;
  const selectedCombo = selectedCombos?.[0] ?? null;
  // A budget checked in two stages (one account covering both divisions) has a combo per
  // stage — every one of them is shown, never only the first (the downloads include all).
  const multiStage = (selectedCombos?.length ?? 0) > 1;

  const PILL_STYLE = (active) => ({
    fontWeight: active ? 700 : 500,
    fontSize: "12px",
    padding: "4px 14px",
    borderRadius: "20px",
    border: `1.5px solid ${active ? "#0070F3" : "#e2e8f0"}`,
    background: active ? "#0070F3" : "transparent",
    color: active ? "white" : "#64748b",
    cursor: "pointer",
    transition: "all 0.15s",
  });

  if (hasPills) {
    return (
      <div className="flex flex-col gap-4">
        <div className="anim-fade-up glass-card-dark rounded-2xl px-5 py-3.5 flex items-center justify-center flex-wrap gap-2">
          <span className="text-sm text-slate-500">בדיקה מפורטת לפי תקציב</span>
        </div>
        <div className="flex gap-2 flex-wrap" dir="rtl">
          {pillBudgets.map((bname) => (
            <button
              key={bname}
              onClick={() => setActiveBudgetName(bname)}
              aria-pressed={effectiveBudget === bname}
              style={PILL_STYLE(effectiveBudget === bname)}
            >
              {bname}
            </button>
          ))}
        </div>
        <UnknownCodesNotice codes={unknownCodes} />
        {selectedCombo ? selectedCombos.map(combo => {
          const label = multiStage && combo.stage ? `${effectiveBudget} (${combo.stage})` : effectiveBudget;
          return combo.not_checked ? (
            <div key={`${combo.budget}-${combo.stage}`} className="anim-fade-up bg-yellow-50 border border-yellow-200 rounded-2xl p-4 text-sm text-yellow-800 text-right" dir="rtl">
              {combo.not_checked_text || `לא ניתן היה לבצע השוואה עבור תקציב ${label} — לא נמצאו נתוני כספים תואמים`}
            </div>
          ) : (
            <Fragment key={`${combo.budget}-${combo.stage}`}>
              <ResultTable
                title={`קיים ב${softwareLabel}, לא משויך בגפן — ${label}`}
                rows={combo.in_finance_not_gefen}
                columns={UNIFIED_COLS} index={1} showSum
                headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)"
              />
              <ResultTable
                title={`משויך בגפן, לא קיים ב${softwareLabel} — ${label}`}
                rows={combo.in_gefen_not_finance}
                columns={UNIFIED_COLS} index={2} showSum
                headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)"
              />
            </Fragment>
          );
        }) : (
          <div className="anim-fade-up bg-yellow-50 border border-yellow-200 rounded-2xl p-4 text-sm text-yellow-800 text-right" dir="rtl">
            {`לא ניתן היה לבצע השוואה עבור תקציב ${effectiveBudget} — לא נמצאו נתוני כספים תואמים`}
          </div>
        )}
      </div>
    );
  }

  // No pills — single combo or no per_combo (legacy path)
  const financeRows = selectedCombo ? selectedCombo.in_finance_not_gefen : (result.rows_finance_not_gefen ?? []);
  const gefenRows   = selectedCombo ? selectedCombo.in_gefen_not_finance  : (result.rows_gefen_not_finance  ?? []);

  return (
    <div className="flex flex-col gap-4">
      <div className="anim-fade-up glass-card-dark rounded-2xl px-5 py-3.5 flex items-center justify-center flex-wrap gap-2">
        <span className="text-sm text-slate-500">
          הבדיקה בוצעה עבור:{" "}
          <span className="font-700 text-slate-700" style={{ fontWeight: 700 }}>{label}</span>
        </span>
        {filtered && (
          <span className="text-xs text-slate-400">
            {finance_rows_checked} מתוך {knownTotal} שורות כספים נבדקו
          </span>
        )}
      </div>
      <UnknownCodesNotice codes={unknownCodes} />
      <ResultTable title={`קיים ב${softwareLabel}, לא משויך בגפן`}
        rows={financeRows} columns={UNIFIED_COLS} index={1} showSum
        headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
      <ResultTable title={`משויך בגפן, לא קיים ב${softwareLabel}`}
        rows={gefenRows} columns={UNIFIED_COLS} index={2} showSum
        headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
    </div>
  );
}

function RejectedTab({ result, rows: rowsOverride, tikhnun: tikhnunProp }) {
  const [activeBudgetIdx, setActiveBudgetIdx] = useState(0);
  const tikhnun = tikhnunProp ?? result.tikhnun;
  const perBudget = tikhnun?.per_budget_rejected;
  const budgets = tikhnun?.budgets;
  const isMultiBudget = budgets && budgets.length > 1;

  if (perBudget != null) {
    if (isMultiBudget) {
      const safeIdx = Math.min(activeBudgetIdx, budgets.length - 1);
      const selectedName = budgets[safeIdx]?.name;
      const rows = perBudget[selectedName] ?? [];
      return (
        <div className="flex flex-col gap-4">
          <div className="flex gap-2 flex-wrap" dir="rtl">
            {budgets.map((b, i) => (
              <button
                key={i}
                onClick={() => setActiveBudgetIdx(i)}
                style={{
                  fontWeight: safeIdx === i ? 700 : 500,
                  fontSize: "12px",
                  padding: "4px 14px",
                  borderRadius: "20px",
                  border: `1.5px solid ${safeIdx === i ? "#0070F3" : "#e2e8f0"}`,
                  background: safeIdx === i ? "#0070F3" : "transparent",
                  color: safeIdx === i ? "white" : "#64748b",
                  cursor: "pointer",
                  transition: "all 0.15s",
                }}
              >
                {b.name}
              </button>
            ))}
          </div>
          {rows.length === 0 ? (
            <div className="glass-card-dark rounded-2xl overflow-hidden">
              <div className="flex items-center justify-center gap-2 py-12">
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
                  <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
                  <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
                </svg>
                <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>אין אסמכתאות שנדחו</span>
              </div>
            </div>
          ) : (
            <ResultTable
              title={`אסמכתאות שנדחו — ${selectedName}`}
              rows={rows}
              columns={REJECTED_COLS}
              index={0}
              showSum
              headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)"
            />
          )}
        </div>
      );
    }
    // Single budget with per_budget_rejected
    const singleRows = Object.values(perBudget)[0] ?? [];
    return (
      <div className="flex flex-col gap-4">
        {singleRows.length === 0 ? (
          <div className="glass-card-dark rounded-2xl overflow-hidden">
            <div className="flex items-center justify-center gap-2 py-12">
              <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
                <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
                <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
              </svg>
              <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>אין אסמכתאות שנדחו</span>
            </div>
          </div>
        ) : (
          <ResultTable title="אסמכתאות שנדחו" rows={singleRows} columns={REJECTED_COLS} index={0} showSum
            headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
        )}
      </div>
    );
  }

  // Fallback: no tikhnun identification — use provided rows or flat list
  const rows = rowsOverride ?? result.rows_gefen_rejected ?? [];
  return (
    <div className="flex flex-col gap-4">
      <ResultTable title="אסמכתאות שנדחו" rows={rows} columns={REJECTED_COLS} index={0} showSum
        headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
    </div>
  );
}

function NoPdfTab({ result, rows: rowsOverride, tikhnun: tikhnunProp }) {
  const [activeBudgetIdx, setActiveBudgetIdx] = useState(0);
  const tikhnun = tikhnunProp ?? result.tikhnun;
  const perBudget = tikhnun?.per_budget_no_pdf;
  const budgets = tikhnun?.budgets;
  const isMultiBudget = budgets && budgets.length > 1;

  if (perBudget != null) {
    if (isMultiBudget) {
      const safeIdx = Math.min(activeBudgetIdx, budgets.length - 1);
      const selectedName = budgets[safeIdx]?.name;
      const rows = perBudget[selectedName] ?? [];
      return (
        <div className="flex flex-col gap-4">
          <div className="flex gap-2 flex-wrap" dir="rtl">
            {budgets.map((b, i) => (
              <button
                key={i}
                onClick={() => setActiveBudgetIdx(i)}
                style={{
                  fontWeight: safeIdx === i ? 700 : 500,
                  fontSize: "12px",
                  padding: "4px 14px",
                  borderRadius: "20px",
                  border: `1.5px solid ${safeIdx === i ? "#0070F3" : "#e2e8f0"}`,
                  background: safeIdx === i ? "#0070F3" : "transparent",
                  color: safeIdx === i ? "white" : "#64748b",
                  cursor: "pointer",
                  transition: "all 0.15s",
                }}
              >
                {b.name}
              </button>
            ))}
          </div>
          {rows.length === 0 ? (
            <div className="glass-card-dark rounded-2xl overflow-hidden">
              <div className="flex items-center justify-center gap-2 py-12">
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
                  <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
                  <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
                </svg>
                <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>אין אסמכתאות ללא PDF</span>
              </div>
            </div>
          ) : (
            <ResultTable
              title={`אסמכתאות ללא PDF — ${selectedName}`}
              rows={rows}
              columns={UNIFIED_COLS}
              index={0}
              showSum
              headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)"
            />
          )}
        </div>
      );
    }
    // Single budget with per_budget_no_pdf
    const singleRows = Object.values(perBudget)[0] ?? [];
    return (
      <div className="flex flex-col gap-4">
        {singleRows.length === 0 ? (
          <div className="glass-card-dark rounded-2xl overflow-hidden">
            <div className="flex items-center justify-center gap-2 py-12">
              <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none">
                <circle cx="8" cy="8" r="7" fill="#16a34a" fillOpacity="0.15"/>
                <path d="M5 8l2 2 4-4" stroke="#16a34a" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
              </svg>
              <span className="text-sm font-700" style={{ fontWeight: 700, color: "#15803d" }}>אין אסמכתאות ללא PDF</span>
            </div>
          </div>
        ) : (
          <ResultTable title="אסמכתאות ללא PDF" rows={singleRows} columns={UNIFIED_COLS} index={0} showSum
            headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
        )}
      </div>
    );
  }

  // Fallback: no tikhnun identification — use provided rows or flat list
  const rows = rowsOverride ?? result.rows_gefen_no_pdf ?? [];
  return (
    <div className="flex flex-col gap-4">
      <ResultTable title="אסמכתאות ללא PDF" rows={rows} columns={UNIFIED_COLS} index={0} showSum
        headerGradient="linear-gradient(135deg, #0c237d 0%, #091a60 100%)" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tikhnun-only result (no gefen files)
// ---------------------------------------------------------------------------

function TikhnunOnlyBanner() {
  return (
    <div className="anim-fade-up glass-card-dark rounded-2xl px-5 py-3.5 flex items-center justify-center">
      <span className="text-sm text-slate-500">
        הועלה{" "}
        <span className="font-700 text-slate-700" style={{ fontWeight: 700 }}>קובץ תכנון בלבד</span>
        {" "}— ניתוח תקציב גפן
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main export
// ---------------------------------------------------------------------------

export default function ResultsView({ result, runId, onNewRun, onTikhnunUpdate = () => {}, schoolId, currentUser, academicYear, schoolStage }) {
  const [activeTab, setActiveTab]       = useState("hashva");
  // Single shared selection driving every multi-budget tikhnun tab (סקירה/תקציב קבוע/
  // יוזמות/ניהול) and the download bar, so switching the pill in any one of them keeps
  // the others (and the downloaded file) in sync. Keyed by budget NAME, not index,
  // since YozmaTab/NihulTab already filter to a tab-specific subset of budgets (not
  // every budget has yozma/nihul data) — a shared name degrades safely per-tab via
  // "fall back to this tab's own first available budget" when absent from that subset.
  const [activeBudgetName, setActiveBudgetName] = useState(null);
  // Resolved 30%/40% multiplier for whichever budget is currently selected in a
  // multi-budget school, reported up by YozmaTab (see onEffectiveMultiplierChange
  // there). Stays null for single-budget schools, where yozmaMultiplier below is
  // already correct on its own.
  const [activeBudgetMultiplier, setActiveBudgetMultiplier] = useState(null);
  // Same two concepts as above, but split per division for a six-year (sheshshnati)
  // school — תיכון and חטיבת ביניים render side by side simultaneously (not as
  // switchable tabs), so each needs its own independent "currently selected budget"/
  // "resolved multiplier" memory; a single shared pair (like above) would incorrectly
  // couple the two divisions' selections together.
  const [activeBudgetNameTikkon, setActiveBudgetNameTikkon] = useState(null);
  const [activeBudgetNameBeinayim, setActiveBudgetNameBeinayim] = useState(null);
  const [activeBudgetMultiplierTikkon, setActiveBudgetMultiplierTikkon] = useState(null);
  const [activeBudgetMultiplierBeinayim, setActiveBudgetMultiplierBeinayim] = useState(null);
  const [yozmaDialogShown, setYozmaDialogShown]             = useState(false);
  const [showYozmaDialog, setShowYozmaDialog]               = useState(false);
  const [yozmaDialogTargetYear, setYozmaDialogTargetYear]   = useState(null);
  // In the dual (six-year school) case, when only one division is still undetermined,
  // only that one is asked about via the single dialog (the resolved one is applied silently).
  const [yozmaDualPending, setYozmaDualPending]             = useState(null); // 'tikkon' | 'beinayim' | 'both' | null
  const [yozmaMultiplier, setYozmaMultiplier]               = useState("03");
  const [yozmaAutoSwitch, setYozmaAutoSwitch]               = useState(false);
  const [yozmaMultiplierTikkon,   setYozmaMultiplierTikkon]   = useState("03");
  const [yozmaAutoSwitchTikkon,   setYozmaAutoSwitchTikkon]   = useState(false);
  const [yozmaMultiplierBeinayim, setYozmaMultiplierBeinayim] = useState("03");
  const [yozmaAutoSwitchBeinayim, setYozmaAutoSwitchBeinayim] = useState(false);

  // Resolves the 30%/40% incentive-model answer from the backend (a previously saved
  // answer, or auto-derived from the school's יעדים data for the prior academic year).
  // Falls back to "needs_prompt" (no persistence) when schoolId/academicYear are unknown —
  // e.g. the standalone /check flow, which has no school context.
  const resolveIncentivePct = async (divisionType, budgetName) => {
    if (!schoolId || !academicYear || !divisionType) {
      return { resolved: false, needs_prompt: true, target_year: null };
    }
    try {
      const { data } = await axios.get(`/schools/${schoolId}/incentive-model`, {
        params: { division_type: divisionType, budget_name: budgetName, academic_year: academicYear },
      });
      return data;
    } catch {
      return { resolved: false, needs_prompt: true, target_year: null };
    }
  };

  const multiplierFromPct = (pct, tikhnunData) => {
    if (pct === 40) return { mul: "04", auto: false };
    if (tikhnunData?.yozma_03?.is_negative) return { mul: "04", auto: true };
    return { mul: "03", auto: false };
  };

  const stageOverride   = result.stage_override;
  const tikhnun         = withResolvedTikhnunStage(result.tikhnun, stageOverride);
  const tikhnunTikkon   = withResolvedTikhnunStage(result.tikhnun_tikkon, stageOverride);
  const tikhnunBeinayim = withResolvedTikhnunStage(result.tikhnun_beinayim, stageOverride);
  const isDualTikhnun   = !!(tikhnunTikkon || tikhnunBeinayim);

  const hasTikhnun      = isDualTikhnun || !!(tikhnun && !tikhnun.error);
  const tikhnunOnly     = !!result.tikhnun_only;

  // Enabled tabs other than the currently active one (used by DownloadSelectModal)
  const availableTabs = TAB_IDS.filter(tab => {
    if (tab === activeTab) return false;
    if (TIKHNUN_ONLY_TABS.includes(tab) && !hasTikhnun) return false;
    if (GEFEN_ONLY_TABS.includes(tab) && tikhnunOnly) return false;
    return true;
  });

  // Compute issues flag for each tab
  const getTabIssues = (tab) => {
    if (tikhnunOnly) {
      if (GEFEN_ONLY_TABS.includes(tab)) return false;
    }
    if (tab === "hashva") {
      const perCombo = result.per_combo_results;
      if (perCombo != null) {
        return Object.values(perCombo).some(
          c => !c.not_checked && (c.in_finance_not_gefen.length + c.in_gefen_not_finance.length > 0)
        );
      }
      const a = (result.rows_finance_not_gefen ?? []).length;
      const b = (result.rows_gefen_not_finance ?? []).length;
      return a + b > 0;
    }
    if (tab === "rejected") return (result.rows_gefen_rejected ?? []).length > 0;
    if (tab === "nopdf")    return (result.rows_gefen_no_pdf ?? []).length > 0;
    if (!hasTikhnun) return false;
    if (tab === "kvua")    return isDualTikhnun
      ? !!(tikhnunTikkon?.kvua_has_issues || tikhnunBeinayim?.kvua_has_issues)
      : !!tikhnun.kvua_has_issues;
    if (tab === "partial") return isDualTikhnun
      ? !!(tikhnunTikkon?.partial_has_issues || tikhnunBeinayim?.partial_has_issues)
      : !!tikhnun.partial_has_issues;
    if (tab === "yozma") {
      if (isDualTikhnun) {
        const yt = yozmaMultiplierTikkon   === "04" ? tikhnunTikkon?.yozma_04   : tikhnunTikkon?.yozma_03;
        const yb = yozmaMultiplierBeinayim === "04" ? tikhnunBeinayim?.yozma_04 : tikhnunBeinayim?.yozma_03;
        return !!(yt?.is_negative || yb?.is_negative);
      }
      const y = yozmaMultiplier === "04" ? tikhnun.yozma_04 : tikhnun.yozma_03;
      return !!(y?.is_negative);
    }
    return false;
  };

  const singleDivisionType = schoolStage && schoolStage !== "sheshshnati" ? schoolStage : null;

  // Whether the 30%/40% answer used by the downloads is known. A multi-budget YozmaTab
  // resolves its own budgets (it is always mounted) and reports null while unanswered.
  const [singleIncentiveResolved, setSingleIncentiveResolved] = useState(false);
  const [dualIncentiveResolved, setDualIncentiveResolved] = useState({ tikkon: false, beinayim: false });
  const hasYozmaPills = (t) => (t?.budgets || []).filter(b => b.yozma_03).length > 1;

  // The downloads need the saved answer even when the יוזמות tab was never opened (a file
  // downloaded from another tab used to fall back to 30%). Read silently — never prompts.
  // SchoolPage swaps the open check (a six-year school's other division) without remounting
  // this view, so another check's answer must never carry over: start every check from the
  // defaults (on the first mount these are the defaults already).
  useEffect(() => {
    setYozmaMultiplier("03"); setYozmaAutoSwitch(false);
    setYozmaMultiplierTikkon("03"); setYozmaAutoSwitchTikkon(false);
    setYozmaMultiplierBeinayim("03"); setYozmaAutoSwitchBeinayim(false);
    setYozmaDialogShown(false);
    setSingleIncentiveResolved(false);
    setDualIncentiveResolved({ tikkon: false, beinayim: false });
    if (!hasTikhnun) return;
    let cancelled = false;
    (async () => {
      if (!isDualTikhnun) {
        if (hasYozmaPills(tikhnun)) return;
        const res = await resolveIncentivePct(singleDivisionType, "גפן");
        if (cancelled || !res.resolved) return;
        const { mul, auto } = multiplierFromPct(res.pct, tikhnun);
        setYozmaMultiplier(mul);
        setYozmaAutoSwitch(auto);
        setSingleIncentiveResolved(true);
        return;
      }
      for (const [division, data, setMul, setAuto] of [
        ["tikkon", tikhnunTikkon, setYozmaMultiplierTikkon, setYozmaAutoSwitchTikkon],
        ["beinayim", tikhnunBeinayim, setYozmaMultiplierBeinayim, setYozmaAutoSwitchBeinayim],
      ]) {
        if (!data || hasYozmaPills(data)) continue;
        const res = await resolveIncentivePct(division, "גפן");
        if (cancelled) return;
        if (!res.resolved) continue;
        const { mul, auto } = multiplierFromPct(res.pct, data);
        setMul(mul);
        setAuto(auto);
        setDualIncentiveResolved(prev => ({ ...prev, [division]: true }));
      }
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const resolveYozmaEntry = async () => {
    if (!isDualTikhnun) {
      const res = await resolveIncentivePct(singleDivisionType, "גפן");
      if (res.resolved) {
        const { mul, auto } = multiplierFromPct(res.pct, tikhnun);
        setYozmaMultiplier(mul);
        setYozmaAutoSwitch(auto);
        setSingleIncentiveResolved(true);
        setYozmaDialogShown(true);
        setActiveTab("yozma");
      } else {
        setYozmaDialogTargetYear(res.target_year);
        setYozmaDualPending(null);
        setShowYozmaDialog(true);
      }
      return;
    }

    const [resT, resB] = await Promise.all([
      resolveIncentivePct("tikkon", "גפן"),
      resolveIncentivePct("beinayim", "גפן"),
    ]);
    if (resT.resolved) {
      const { mul, auto } = multiplierFromPct(resT.pct, tikhnunTikkon);
      setYozmaMultiplierTikkon(mul);
      setYozmaAutoSwitchTikkon(auto);
      setDualIncentiveResolved(prev => ({ ...prev, tikkon: true }));
    }
    if (resB.resolved) {
      const { mul, auto } = multiplierFromPct(resB.pct, tikhnunBeinayim);
      setYozmaMultiplierBeinayim(mul);
      setYozmaAutoSwitchBeinayim(auto);
      setDualIncentiveResolved(prev => ({ ...prev, beinayim: true }));
    }
    if (resT.resolved && resB.resolved) {
      setYozmaDialogShown(true);
      setActiveTab("yozma");
      return;
    }
    setYozmaDialogTargetYear((!resT.resolved ? resT.target_year : null) ?? (!resB.resolved ? resB.target_year : null));
    if (!resT.resolved && !resB.resolved) setYozmaDualPending("both");
    else setYozmaDualPending(!resT.resolved ? "tikkon" : "beinayim");
    setShowYozmaDialog(true);
  };

  const handleTabClick = (tab) => {
    if (TIKHNUN_ONLY_TABS.includes(tab) && !hasTikhnun) return;
    if (GEFEN_ONLY_TABS.includes(tab) && tikhnunOnly) return;
    if (tab === "yozma" && hasTikhnun && !yozmaDialogShown) {
      const _budgetsWithYozma = (tikhnun?.budgets || []).filter(b => b.yozma_03);
      if (_budgetsWithYozma.length <= 1) {
        resolveYozmaEntry();
        return;
      }
    }
    setActiveTab(tab);
  };

  const saveIncentiveAnswer = (divisionType, met) => {
    if (!schoolId || !academicYear || !divisionType) return;
    axios.patch(`/schools/${schoolId}/incentive-model`, {
      division_type: divisionType, budget_name: "גפן", academic_year: academicYear, met,
    }).catch(() => {});
  };

  const handleYozmaAnswer = (answer) => {
    setShowYozmaDialog(false);
    const met = answer === "yes";

    if (isDualTikhnun && yozmaDualPending && yozmaDualPending !== "both") {
      const division = yozmaDualPending;
      const tikhnunData = division === "tikkon" ? tikhnunTikkon : tikhnunBeinayim;
      const { mul, auto } = multiplierFromPct(met ? 40 : 30, tikhnunData);
      if (division === "tikkon") { setYozmaMultiplierTikkon(mul); setYozmaAutoSwitchTikkon(auto); }
      else { setYozmaMultiplierBeinayim(mul); setYozmaAutoSwitchBeinayim(auto); }
      setDualIncentiveResolved(prev => ({ ...prev, [division]: true }));
      saveIncentiveAnswer(division, met);
      setYozmaDialogShown(true);
      setYozmaDualPending(null);
      setActiveTab("yozma");
      return;
    }

    const { mul, auto } = multiplierFromPct(met ? 40 : 30, tikhnun);
    setYozmaMultiplier(mul);
    setYozmaAutoSwitch(auto);
    setSingleIncentiveResolved(true);
    saveIncentiveAnswer(singleDivisionType, met);
    setYozmaDialogShown(true);
    setActiveTab("yozma");
  };

  const handleDualYozmaAnswer = (tikkonAns, beinayimAns) => {
    setShowYozmaDialog(false);
    const { mul: mulT, auto: autoT } = multiplierFromPct(tikkonAns === "yes" ? 40 : 30, tikhnunTikkon);
    const { mul: mulB, auto: autoB } = multiplierFromPct(beinayimAns === "yes" ? 40 : 30, tikhnunBeinayim);
    setYozmaMultiplierTikkon(mulT);
    setYozmaAutoSwitchTikkon(autoT);
    setYozmaMultiplierBeinayim(mulB);
    setYozmaAutoSwitchBeinayim(autoB);
    setDualIncentiveResolved({ tikkon: true, beinayim: true });
    saveIncentiveAnswer("tikkon", tikkonAns === "yes");
    saveIncentiveAnswer("beinayim", beinayimAns === "yes");
    setYozmaDialogShown(true);
    setYozmaDualPending(null);
    setActiveTab("yozma");
  };

  const handleToggleMultiplierSingle = (newMult) => {
    setYozmaMultiplier(newMult);
    setYozmaAutoSwitch(false);
    setSingleIncentiveResolved(true);
    saveIncentiveAnswer(singleDivisionType, newMult === "04");
  };
  const handleToggleMultiplierTikkon = (newMult) => {
    setYozmaMultiplierTikkon(newMult);
    setYozmaAutoSwitchTikkon(false);
    setDualIncentiveResolved(prev => ({ ...prev, tikkon: true }));
    saveIncentiveAnswer("tikkon", newMult === "04");
  };
  const handleToggleMultiplierBeinayim = (newMult) => {
    setYozmaMultiplierBeinayim(newMult);
    setYozmaAutoSwitchBeinayim(false);
    setDualIncentiveResolved(prev => ({ ...prev, beinayim: true }));
    saveIncentiveAnswer("beinayim", newMult === "04");
  };

  const yozmaUnresolved = hasYozmaPills(tikhnun) ? activeBudgetMultiplier == null : !singleIncentiveResolved;
  const yozmaUnresolvedTikkon = hasYozmaPills(tikhnunTikkon) ? activeBudgetMultiplierTikkon == null : !dualIncentiveResolved.tikkon;
  const yozmaUnresolvedBeinayim = hasYozmaPills(tikhnunBeinayim) ? activeBudgetMultiplierBeinayim == null : !dualIncentiveResolved.beinayim;
  const askYozmaAnswer = () => handleTabClick("yozma");

  return (
    <div className="flex flex-col gap-5" dir="rtl">
      {showYozmaDialog && !isDualTikhnun && (
        <YozmaDialog targetYear={yozmaDialogTargetYear} onAnswer={handleYozmaAnswer} onCancel={() => setShowYozmaDialog(false)} />
      )}
      {showYozmaDialog && isDualTikhnun && yozmaDualPending && yozmaDualPending !== "both" && (
        <YozmaDialog
          targetYear={yozmaDialogTargetYear}
          divisionLabel={
            yozmaDualPending === "tikkon"
              ? dualLabel(tikhnunTikkon, "tikkon")
              : dualLabel(tikhnunBeinayim, "beinayim")
          }
          onAnswer={handleYozmaAnswer}
          onCancel={() => { setShowYozmaDialog(false); setYozmaDualPending(null); }}
        />
      )}
      {showYozmaDialog && isDualTikhnun && yozmaDualPending === "both" && (
        <YozmaDualDialog
          tikkonLabel={dualLabel(tikhnunTikkon, "tikkon")}
          beinayimLabel={dualLabel(tikhnunBeinayim, "beinayim")}
          targetYear={yozmaDialogTargetYear}
          onAnswer={handleDualYozmaAnswer}
          onCancel={() => { setShowYozmaDialog(false); setYozmaDualPending(null); }}
        />
      )}

      {tikhnunOnly && <TikhnunOnlyBanner />}

      <TabBar
        activeTab={activeTab}
        hasTikhnun={hasTikhnun}
        tikhnunOnly={tikhnunOnly}
        getTabIssues={getTabIssues}
        onTabClick={handleTabClick}
      />

      <div className="min-h-0">
        {activeTab === "hashva" && (
          tikhnunOnly
            ? (
              <div className="flex flex-col gap-4">
                <GefenOnlyNotice title="קיים בתוכנת הכספים, לא משויך בגפן" index={0} />
                <GefenOnlyNotice title="משויך בגפן, לא קיים בתוכנת הכספים" index={1} />
              </div>
            )
            : <HashvaTab result={result} activeBudgetName={activeBudgetName} setActiveBudgetName={setActiveBudgetName} />
        )}
        {activeTab === "sikar" && !isDualTikhnun && (() => {
          const summary = result.summary;
          const showBedika = !tikhnunOnly && !result.gefen_only && summary;
          const { division, finance_rows_total, finance_rows_checked, finance_file } = summary ?? {};
          const { filtered, knownTotal } = financeStageFilter(summary);
          const unknownCodes = unknownCodesOf(result);
          return (
            <div className="flex flex-col gap-4">
              <UnknownCodesNotice codes={unknownCodes} />
              {hasTikhnun && <SikarTab tikhnun={tikhnun} activeBudgetName={activeBudgetName} setActiveBudgetName={setActiveBudgetName} />}
              {showBedika && (
                <>
                  <div className="mt-6 mb-1">
                    <h2 className="text-xs font-700 text-slate-400 tracking-widest uppercase text-center" style={{ fontWeight: 700 }}>פרטי הבדיקה</h2>
                  </div>
                  {hasTikhnun && tikhnun?.filename && (
                    <SummaryBlock title="קבצי תכנון" index={2}>
                      <div className="px-2">
                        <InfoGrid rows={[
                          { label: "שם קובץ", value: tikhnun.filename },
                          { label: "שלב",     value: tikhnun.school_stage },
                        ]} />
                      </div>
                    </SummaryBlock>
                  )}
                  <SummaryBlock title="קבצי דיווח ביצוע" index={3}>
                    <GefenFilesDetail gefen_files={summary.gefen_files ?? []} gefen_rows={summary.gefen_rows} gefen_merge_note={summary.gefen_merge_note} stageOverride={stageOverride} />
                  </SummaryBlock>
                  <SummaryBlock title="קבצים מתוכנת הכספים" index={4}>
                    <div className="px-2 flex flex-col gap-2">
                      <InfoGrid rows={[
                        { label: "שם קובץ",          value: finance_file?.filename },
                        { label: "סוג תוכנה",         value: finance_file?.software },
                        { label: "שלב",               value: resolveStageLabel(division, stageOverride) },
                        { label: "אסמכתאות שזוהו",   value: (finance_rows_total ?? 0) + (finance_file?.cancelled_rows ?? 0) },
                        { label: "אסמכתאות מבוטלות", value: finance_file?.cancelled_rows ?? null },
                      ]} />
                      <div className="pt-3 border-t border-slate-100 flex flex-col gap-1">
                        {filtered && (
                          <p className="text-xs text-slate-500">
                            {`מתוך ${knownTotal} שורות כספים, ${finance_rows_checked} שייכות לשלב שנבדק.`}
                          </p>
                        )}
                        <UnknownFinanceRowsLine summary={summary} codes={unknownCodes} />
                        <p className="text-sm font-700 text-slate-700" style={{ fontWeight: 700 }}>
                          {`סה"כ ${finance_rows_checked} אסמכתאות ייחודיות`}
                        </p>
                      </div>
                    </div>
                  </SummaryBlock>
                  <SummaryBlock title="מסקנה ותהליך הבדיקה" index={5}>
                    <div className="px-2 flex flex-col gap-2">
                      <InfoGrid rows={[
                        { label: "גפן",          value: (summary.gefen_files ?? []).length === 1
                          ? `הועלה קובץ דיווח ביצוע עבור ${resolveStageLabel(division, stageOverride)}`
                          : `הועלו קבצי דיווח ביצוע עבור ${resolveStageLabel(division, stageOverride)}` },
                        { label: "תוכנת כספים", value: `הועלה קובץ ${finance_file?.software ?? "כספים"} עבור ${filtered ? STAGE_LABELS["both"] : resolveStageLabel(division, stageOverride)}` },
                      ]} />
                      <div className="pt-3 border-t border-slate-100">
                        <p className="text-sm font-700 text-slate-700" style={{ fontWeight: 700 }}>
                          {filtered
                            ? `לכן הבדיקה בוצעה עבור ${resolveStageLabel(division, stageOverride)} בלבד.`
                            : `לכן הבדיקה בוצעה עבור ${resolveStageLabel(division, stageOverride)}.`}
                        </p>
                      </div>
                    </div>
                  </SummaryBlock>
                </>
              )}
            </div>
          );
        })()}
        {activeTab === "sikar" && isDualTikhnun && (() => {
          const summary = result.summary;
          const showBedika = !tikhnunOnly && !result.gefen_only && summary;
          const { division, finance_rows_total, finance_rows_checked, finance_file } = summary ?? {};
          const { filtered, knownTotal } = financeStageFilter(summary);
          const unknownCodes = unknownCodesOf(result);
          const hasBothTikhnun = !!(tikhnunTikkon && tikhnunBeinayim);
          return (
            <div className="flex flex-col gap-24">
              <UnknownCodesNotice codes={unknownCodes} />
              {tikhnunTikkon && (
                <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}>
                  <SikarTab tikhnun={tikhnunTikkon} activeBudgetName={activeBudgetNameTikkon} setActiveBudgetName={setActiveBudgetNameTikkon} />
                </DualTikhnunSection>
              )}
              {tikhnunBeinayim && (
                <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}>
                  <SikarTab tikhnun={tikhnunBeinayim} activeBudgetName={activeBudgetNameBeinayim} setActiveBudgetName={setActiveBudgetNameBeinayim} />
                </DualTikhnunSection>
              )}
              {showBedika && (
                <div className="flex flex-col gap-4">
                  <div className="mt-2 mb-1">
                    <h2 className="text-xs font-700 text-slate-400 tracking-widest uppercase text-center" style={{ fontWeight: 700 }}>פרטי הבדיקה</h2>
                  </div>
                  {(tikhnunTikkon || tikhnunBeinayim) && (
                    <SummaryBlock title="קבצי תכנון" index={2}>
                      {hasBothTikhnun ? (
                        <div className="flex items-start gap-0">
                          <div className="flex-1 px-2">
                            <InfoGrid rows={[
                              { label: "שם קובץ", value: tikhnunTikkon.filename },
                              { label: "שלב",     value: tikhnunTikkon.school_stage },
                            ]} />
                          </div>
                          <div className="w-px self-stretch bg-slate-100 mx-3" />
                          <div className="flex-1 px-2">
                            <InfoGrid rows={[
                              { label: "שם קובץ", value: tikhnunBeinayim.filename },
                              { label: "שלב",     value: tikhnunBeinayim.school_stage },
                            ]} />
                          </div>
                        </div>
                      ) : (
                        <div className="px-2">
                          <InfoGrid rows={[
                            { label: "שם קובץ", value: (tikhnunTikkon ?? tikhnunBeinayim).filename },
                            { label: "שלב",     value: (tikhnunTikkon ?? tikhnunBeinayim).school_stage },
                          ]} />
                        </div>
                      )}
                    </SummaryBlock>
                  )}
                  <SummaryBlock title="קבצי דיווח ביצוע" index={3}>
                    <GefenFilesDetail gefen_files={summary.gefen_files ?? []} gefen_rows={summary.gefen_rows} gefen_merge_note={summary.gefen_merge_note} stageOverride={stageOverride} />
                  </SummaryBlock>
                  <SummaryBlock title="קבצים מתוכנת הכספים" index={4}>
                    <div className="px-2 flex flex-col gap-2">
                      <InfoGrid rows={[
                        { label: "שם קובץ",          value: finance_file?.filename },
                        { label: "סוג תוכנה",         value: finance_file?.software },
                        { label: "שלב",               value: resolveStageLabel(division, stageOverride) },
                        { label: "אסמכתאות שזוהו",   value: (finance_rows_total ?? 0) + (finance_file?.cancelled_rows ?? 0) },
                        { label: "אסמכתאות מבוטלות", value: finance_file?.cancelled_rows ?? null },
                      ]} />
                      <div className="pt-3 border-t border-slate-100 flex flex-col gap-1">
                        {filtered && (
                          <p className="text-xs text-slate-500">
                            {`מתוך ${knownTotal} שורות כספים, ${finance_rows_checked} שייכות לשלב שנבדק.`}
                          </p>
                        )}
                        <UnknownFinanceRowsLine summary={summary} codes={unknownCodes} />
                        <p className="text-sm font-700 text-slate-700" style={{ fontWeight: 700 }}>
                          {`סה"כ ${finance_rows_checked} אסמכתאות ייחודיות`}
                        </p>
                      </div>
                    </div>
                  </SummaryBlock>
                  <SummaryBlock title="מסקנה ותהליך הבדיקה" index={5}>
                    <div className="px-2 flex flex-col gap-2">
                      <InfoGrid rows={[
                        { label: "גפן",          value: (summary.gefen_files ?? []).length === 1
                          ? `הועלה קובץ דיווח ביצוע עבור ${resolveStageLabel(division, stageOverride)}`
                          : `הועלו קבצי דיווח ביצוע עבור ${resolveStageLabel(division, stageOverride)}` },
                        { label: "תוכנת כספים", value: `הועלה קובץ ${finance_file?.software ?? "כספים"} עבור ${filtered ? STAGE_LABELS["both"] : resolveStageLabel(division, stageOverride)}` },
                      ]} />
                      <div className="pt-3 border-t border-slate-100">
                        <p className="text-sm font-700 text-slate-700" style={{ fontWeight: 700 }}>
                          {filtered
                            ? `לכן הבדיקה בוצעה עבור ${resolveStageLabel(division, stageOverride)} בלבד.`
                            : `לכן הבדיקה בוצעה עבור ${resolveStageLabel(division, stageOverride)}.`}
                        </p>
                      </div>
                    </div>
                  </SummaryBlock>
                </div>
              )}
            </div>
          );
        })()}
        {activeTab === "rejected" && !isDualTikhnun && <RejectedTab result={result} />}
        {activeTab === "rejected" && isDualTikhnun && (() => {
          const { tikkon, beinayim } = splitByDivision(result.rows_gefen_rejected ?? []);
          return (
            <div className="flex flex-col gap-24">
              {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><RejectedTab result={result} rows={tikkon} tikhnun={tikhnunTikkon} /></DualTikhnunSection>}
              {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><RejectedTab result={result} rows={beinayim} tikhnun={tikhnunBeinayim} /></DualTikhnunSection>}
            </div>
          );
        })()}
        {activeTab === "nopdf" && !isDualTikhnun && <NoPdfTab result={result} />}
        {activeTab === "nopdf" && isDualTikhnun && (() => {
          const { tikkon, beinayim } = splitByDivision(result.rows_gefen_no_pdf ?? []);
          return (
            <div className="flex flex-col gap-24">
              {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><NoPdfTab result={result} rows={tikkon}   tikhnun={tikhnunTikkon} /></DualTikhnunSection>}
              {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><NoPdfTab result={result} rows={beinayim} tikhnun={tikhnunBeinayim} /></DualTikhnunSection>}
            </div>
          );
        })()}
        {activeTab === "kvua" && !isDualTikhnun && <KvuaTab tikhnun={hasTikhnun ? tikhnun : null} activeBudgetName={activeBudgetName} setActiveBudgetName={setActiveBudgetName} />}
        {activeTab === "kvua" && isDualTikhnun && (
          <div className="flex flex-col gap-24">
            {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><KvuaTab tikhnun={tikhnunTikkon} activeBudgetName={activeBudgetNameTikkon} setActiveBudgetName={setActiveBudgetNameTikkon} /></DualTikhnunSection>}
            {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><KvuaTab tikhnun={tikhnunBeinayim} activeBudgetName={activeBudgetNameBeinayim} setActiveBudgetName={setActiveBudgetNameBeinayim} /></DualTikhnunSection>}
          </div>
        )}
        {activeTab === "partial" && !isDualTikhnun && (
          <PartialTab tikhnun={hasTikhnun ? tikhnun : null} activeBudgetName={activeBudgetName} setActiveBudgetName={setActiveBudgetName}
            schoolId={schoolId} division="main" currentUser={currentUser} />
        )}
        {activeTab === "partial" && isDualTikhnun && (
          <div className="flex flex-col gap-24">
            {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><PartialTab tikhnun={tikhnunTikkon} schoolId={schoolId} division="tikkon" currentUser={currentUser} activeBudgetName={activeBudgetNameTikkon} setActiveBudgetName={setActiveBudgetNameTikkon} /></DualTikhnunSection>}
            {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><PartialTab tikhnun={tikhnunBeinayim} schoolId={schoolId} division="beinayim" currentUser={currentUser} activeBudgetName={activeBudgetNameBeinayim} setActiveBudgetName={setActiveBudgetNameBeinayim} /></DualTikhnunSection>}
          </div>
        )}
        <div style={{ display: activeTab === "yozma" && !isDualTikhnun ? undefined : "none" }}>
          <YozmaTab
            tikhnun={hasTikhnun ? tikhnun : null}
            multiplier={yozmaMultiplier}
            autoSwitch={yozmaAutoSwitch}
            schoolId={schoolId}
            academicYear={academicYear}
            divisionType={singleDivisionType}
            onToggleMultiplier={handleToggleMultiplierSingle}
            activeBudgetName={activeBudgetName}
            setActiveBudgetName={setActiveBudgetName}
            onEffectiveMultiplierChange={setActiveBudgetMultiplier}
          />
        </div>
        <div className="flex flex-col gap-24" style={{ display: activeTab === "yozma" && isDualTikhnun ? undefined : "none" }}>
          {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><YozmaTab tikhnun={tikhnunTikkon} multiplier={yozmaMultiplierTikkon} autoSwitch={yozmaAutoSwitchTikkon} schoolId={schoolId} academicYear={academicYear} divisionType="tikkon" onToggleMultiplier={handleToggleMultiplierTikkon} activeBudgetName={activeBudgetNameTikkon} setActiveBudgetName={setActiveBudgetNameTikkon} onEffectiveMultiplierChange={setActiveBudgetMultiplierTikkon} /></DualTikhnunSection>}
          {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><YozmaTab tikhnun={tikhnunBeinayim} multiplier={yozmaMultiplierBeinayim} autoSwitch={yozmaAutoSwitchBeinayim} schoolId={schoolId} academicYear={academicYear} divisionType="beinayim" onToggleMultiplier={handleToggleMultiplierBeinayim} activeBudgetName={activeBudgetNameBeinayim} setActiveBudgetName={setActiveBudgetNameBeinayim} onEffectiveMultiplierChange={setActiveBudgetMultiplierBeinayim} /></DualTikhnunSection>}
        </div>
        {activeTab === "nihul" && !isDualTikhnun && (
          <NihulTab tikhnun={hasTikhnun ? tikhnun : null} activeBudgetName={activeBudgetName} setActiveBudgetName={setActiveBudgetName} />
        )}
        {activeTab === "nihul" && isDualTikhnun && (
          <div className="flex flex-col gap-24">
            {tikhnunTikkon   && <DualTikhnunSection label={dualLabel(tikhnunTikkon, "tikkon")}><NihulTab tikhnun={tikhnunTikkon} activeBudgetName={activeBudgetNameTikkon} setActiveBudgetName={setActiveBudgetNameTikkon} /></DualTikhnunSection>}
            {tikhnunBeinayim && <DualTikhnunSection label={dualLabel(tikhnunBeinayim, "beinayim")}><NihulTab tikhnun={tikhnunBeinayim} activeBudgetName={activeBudgetNameBeinayim} setActiveBudgetName={setActiveBudgetNameBeinayim} /></DualTikhnunSection>}
          </div>
        )}
      </div>

      {isDualTikhnun ? (
        <div className="flex flex-col gap-5">
          {tikhnunTikkon && (
            <DualTikhnunSection label={`הורדה - ${dualLabel(tikhnunTikkon, "tikkon")}`}>
              <TabDownloadBar
                activeTab={activeTab}
                runId={runId}
                hasTikhnun={!!tikhnunTikkon}
                tikhnunOnly={tikhnunOnly}
                yozmaMultiplier={activeBudgetMultiplierTikkon ?? yozmaMultiplierTikkon}
                yozmaUnresolved={yozmaUnresolvedTikkon}
                onNeedYozmaAnswer={askYozmaAnswer}
                availableTabs={availableTabs}
                onNewRun={onNewRun}
                activeBudgetName={activeBudgetNameTikkon}
                division="tikkon"
              />
            </DualTikhnunSection>
          )}
          {tikhnunBeinayim && (
            <DualTikhnunSection label={`הורדה - ${dualLabel(tikhnunBeinayim, "beinayim")}`}>
              <TabDownloadBar
                activeTab={activeTab}
                runId={runId}
                hasTikhnun={!!tikhnunBeinayim}
                tikhnunOnly={tikhnunOnly}
                yozmaMultiplier={activeBudgetMultiplierBeinayim ?? yozmaMultiplierBeinayim}
                yozmaUnresolved={yozmaUnresolvedBeinayim}
                onNeedYozmaAnswer={askYozmaAnswer}
                availableTabs={availableTabs}
                onNewRun={onNewRun}
                activeBudgetName={activeBudgetNameBeinayim}
                division="beinayim"
                showNewRunButton={!tikhnunTikkon}
              />
            </DualTikhnunSection>
          )}
        </div>
      ) : (
        <TabDownloadBar
          activeTab={activeTab}
          runId={runId}
          hasTikhnun={hasTikhnun}
          tikhnunOnly={tikhnunOnly}
          yozmaMultiplier={activeBudgetMultiplier ?? yozmaMultiplier}
          yozmaUnresolved={yozmaUnresolved}
          onNeedYozmaAnswer={askYozmaAnswer}
          availableTabs={availableTabs}
          onNewRun={onNewRun}
          activeBudgetName={activeBudgetName}
        />
      )}
    </div>
  );
}
