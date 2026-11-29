import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { DatePickerPopover } from "./meetings/DatePickerPopover";
import { CONTROL_LETTER_STATUS_OPTIONS } from "./controlLetter/constants";
import { accountLabel } from "../constants/gefenAccounts";
import { DEFAULT_ACADEMIC_YEAR, hasAcademicYearEnded, controlLetterLockedMessage } from "../constants/academicYears";

const DIVISION_LABEL = { tikkon: "תיכון", beinayim: "חטיבת ביניים", yesodi: "יסודי", other: "אחר" };

function formatDDMMYY(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y.slice(2)}`;
}

// Calendar-day addition (not business days) — received_date + days_to_answer.
function addDaysISO(iso, days) {
  if (!iso || days === null || days === undefined || days === "") return "";
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return "";
  d.setDate(d.getDate() + Number(days));
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${dd}`;
}

// Divisions are derived from school.stage (not gefen_accounts, which aren't guaranteed to
// exist for every school) — a שש-שנתי school has both תיכון and חטיבת ביניים; every other
// stage maps to a single division matching the stage value itself.
function divisionsForStage(stage) {
  if (stage === "sheshshnati") return ["tikkon", "beinayim"];
  if (DIVISION_LABEL[stage]) return [stage];
  return ["other"];
}

// Letters are per academic year (one row per school + division + year). A year's letter
// arrives only after it ends, so a year that hasn't ended is read-only (`lockedMessage`) —
// the server refuses such writes too (409 control_letter_year_open).
export function ControlLetterTab({ schoolId, schoolStage, accounts = [], academicYear = DEFAULT_ACADEMIC_YEAR }) {
  const [rowsByDivision, setRowsByDivision] = useState({});
  const [loading, setLoading] = useState(true);
  const lockedMessage = hasAcademicYearEnded(academicYear) ? null : controlLetterLockedMessage(academicYear);

  useEffect(() => {
    if (!schoolId) return;
    let alive = true;
    setLoading(true);
    axios.get(`/schools/${schoolId}/control-letters`, { params: { academic_year: academicYear } })
      .then(res => {
        if (!alive) return;
        const map = {};
        for (const r of (res.data || [])) map[r.division_type] = r;
        setRowsByDivision(map);
      })
      .catch(() => { if (alive) setRowsByDivision({}); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [schoolId, academicYear]);

  function saveField(divisionType, field, value) {
    if (lockedMessage) return;
    setRowsByDivision(prev => ({ ...prev, [divisionType]: { ...(prev[divisionType] || {}), [field]: value } }));
    axios.put(`/schools/${schoolId}/control-letters/${divisionType}`, { [field]: value }, { params: { academic_year: academicYear } })
      .then(res => {
        setRowsByDivision(prev => ({ ...prev, [divisionType]: { ...(prev[divisionType] || {}), ...res.data } }));
      })
      .catch(() => {
        /* non-fatal — local draft still reflects the attempted change */
      });
  }

  function handleFileChange(divisionType, data) {
    setRowsByDivision(prev => ({ ...prev, [divisionType]: { ...(prev[divisionType] || {}), ...data } }));
  }

  // One section per Gefen account of the selected year (a school with none falls back to its
  // stage), plus any division that already has a letter of this year.
  const baseDivisions = accounts.length ? accounts.map(a => a.division_type) : divisionsForStage(schoolStage);
  const divisions = [...baseDivisions, ...Object.keys(rowsByDivision).filter(dt => !baseDivisions.includes(dt))];
  const divisionLabel = dt => accountLabel(accounts.find(a => a.division_type === dt)) || DIVISION_LABEL[dt] || "חטיבה";

  if (loading) {
    return (
      <div role="status" aria-label="טוען מכתבי בקרה" className="flex justify-center py-10">
        <div aria-hidden="true" className="spinner w-8 h-8" />
      </div>
    );
  }

  return (
    <div dir="rtl">
      {divisions.map((divisionType, i) => (
        <div key={divisionType} className={i === divisions.length - 1 ? "" : "mb-12"}>
          {divisions.length > 1 && (
            <h2 className="text-lg font-bold text-slate-900 mb-3">
              {divisionLabel(divisionType)}
            </h2>
          )}
          <ControlLetterTable
            schoolId={schoolId}
            divisionType={divisionType}
            academicYear={academicYear}
            lockedMessage={lockedMessage}
            row={rowsByDivision[divisionType] || {}}
            onSaveField={(field, value) => saveField(divisionType, field, value)}
            onFileChange={data => handleFileChange(divisionType, data)}
          />
        </div>
      ))}
    </div>
  );
}

// Disabled controls get no mouse events, so the hover text sits on a wrapper.
function LockHint({ message, children }) {
  if (!message) return children;
  return <span title={message} className="inline-block cursor-not-allowed">{children}</span>;
}

function ControlLetterTable({ schoolId, divisionType, academicYear, lockedMessage, row, onSaveField, onFileChange }) {
  const locked = !!lockedMessage;
  const targetDate = formatDDMMYY(addDaysISO(row.received_date, row.days_to_answer));
  return (
    <div className="glass-card rounded-2xl overflow-hidden">
      <div className="overflow-auto dash-scroll-x">
        <table className="w-full text-sm border-collapse">
          <thead>
            <tr
              className="border-b border-slate-200"
              style={{ background: "rgba(241,245,249,0.97)" }}
            >
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">תאריך קבלה</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">מס' ימים לתשובה</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">תאריך יעד</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">מכתב מקורי</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">סטטוס</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold border-l border-slate-200 whitespace-nowrap">הערות</th>
              <th scope="col" className="text-right px-4 py-3 text-slate-900 font-semibold whitespace-nowrap">מכתב תשובה</th>
            </tr>
          </thead>
          <tbody>
            <tr className="border-b border-slate-100">
              <td className="px-4 py-3 border-l border-slate-100 align-top">
                <LockHint message={lockedMessage}>
                  <ReceivedDateCell value={row.received_date} disabled={locked} onChange={v => onSaveField("received_date", v)} />
                </LockHint>
              </td>
              <td className="px-4 py-3 border-l border-slate-100 align-top">
                <LockHint message={lockedMessage}>
                  <DaysToAnswerInput value={row.days_to_answer} disabled={locked} onSave={v => onSaveField("days_to_answer", v)} />
                </LockHint>
              </td>
              <td className="px-4 py-3 border-l border-slate-100 align-top text-slate-600 whitespace-nowrap">
                {targetDate || <span className="text-slate-300">—</span>}
              </td>
              <td className="px-4 py-3 border-l border-slate-100 align-top">
                <PdfAttachmentCell
                  schoolId={schoolId}
                  divisionType={divisionType}
                  academicYear={academicYear}
                  lockedMessage={lockedMessage}
                  kind="original"
                  fileName={row.original_letter_file_name}
                  onChange={onFileChange}
                />
              </td>
              <td className="px-4 py-3 border-l border-slate-100 align-top">
                <LockHint message={lockedMessage}>
                  <StatusDropdown value={row.status} disabled={locked} onChange={v => onSaveField("status", v)} />
                </LockHint>
              </td>
              <td className="px-4 py-3 border-l border-slate-100 align-top">
                <LockHint message={lockedMessage}>
                  <NotesInput value={row.notes} disabled={locked} onSave={v => onSaveField("notes", v)} />
                </LockHint>
              </td>
              <td className="px-4 py-3 align-top">
                <PdfAttachmentCell
                  schoolId={schoolId}
                  divisionType={divisionType}
                  academicYear={academicYear}
                  lockedMessage={lockedMessage}
                  kind="response"
                  fileName={row.response_letter_file_name}
                  onChange={onFileChange}
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ReceivedDateCell({ value, disabled, onChange }) {
  const [show, setShow] = useState(false);
  const anchorRef = useRef(null);
  return (
    <div className="relative flex items-center gap-1.5">
      <button
        type="button"
        ref={anchorRef}
        onClick={() => setShow(o => !o)}
        disabled={disabled}
        className="text-sm text-right hover:text-blue-600 transition-colors cursor-pointer font-medium text-slate-700 whitespace-nowrap disabled:pointer-events-none disabled:opacity-60"
      >
        {value ? formatDDMMYY(value) : <span className="text-slate-300 font-normal">בחר תאריך</span>}
      </button>
      {value && (
        <button
          type="button"
          onClick={() => onChange(null)}
          disabled={disabled}
          aria-label="נקה תאריך קבלה"
          className="text-slate-300 hover:text-red-500 transition-colors text-xs leading-none disabled:pointer-events-none disabled:opacity-40"
        >
          ✕
        </button>
      )}
      {show && !disabled && (
        <DatePickerPopover
          value={value}
          anchorRef={anchorRef}
          onChange={v => { setShow(false); onChange(v); }}
          onClose={() => setShow(false)}
        />
      )}
    </div>
  );
}

function DaysToAnswerInput({ value, disabled, onSave }) {
  const [draft, setDraft] = useState(value ?? "");
  useEffect(() => { setDraft(value ?? ""); }, [value]);
  return (
    <input
      type="number"
      min="0"
      disabled={disabled}
      value={draft}
      onChange={e => setDraft(e.target.value)}
      onBlur={() => onSave(draft === "" ? null : Number(draft))}
      aria-label="מס' ימים לתשובה"
      className="w-20 px-2 py-1 text-sm border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/40 disabled:bg-slate-50 disabled:pointer-events-none"
    />
  );
}

function NotesInput({ value, disabled, onSave }) {
  const [draft, setDraft] = useState(value ?? "");
  useEffect(() => { setDraft(value ?? ""); }, [value]);
  return (
    <input
      type="text"
      disabled={disabled}
      value={draft}
      onChange={e => setDraft(e.target.value)}
      onBlur={() => onSave(draft === "" ? null : draft)}
      aria-label="הערות"
      placeholder="הערות..."
      className="w-48 px-2 py-1 text-sm border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/40 disabled:bg-slate-50 disabled:pointer-events-none"
    />
  );
}

const ADMIN_FIELD_CLS = "text-sm text-slate-700 border rounded-md px-2 py-0.5 bg-transparent border-slate-300 focus:outline-none focus:ring-1 focus:border-blue-400 focus:ring-blue-100";

function StatusDropdown({ value, disabled, onChange }) {
  return (
    <div>
      <label className="sr-only">סטטוס</label>
      <select
        value={value || ""}
        disabled={disabled}
        aria-label="סטטוס"
        onChange={e => onChange(e.target.value || null)}
        className={`${ADMIN_FIELD_CLS} w-32 disabled:bg-slate-50 disabled:pointer-events-none`}
      >
        {CONTROL_LETTER_STATUS_OPTIONS.map(o => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </div>
  );
}

function PdfAttachmentCell({ schoolId, divisionType, academicYear, lockedMessage, kind, fileName, onChange }) {
  const [busy, setBusy] = useState(false);
  const inputRef = useRef(null);
  const endpoint = `/schools/${schoolId}/control-letters/${divisionType}/${kind}-file`;
  const yearParams = { academic_year: academicYear };

  async function handleUpload(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
      window.alert("ניתן להעלות קובצי PDF בלבד");
      return;
    }
    const formData = new FormData();
    formData.append("file", file);
    setBusy(true);
    try {
      const res = await axios.post(endpoint, formData, { params: yearParams });
      onChange(res.data);
    } catch {
      /* non-fatal — user can retry the upload */
    } finally {
      setBusy(false);
    }
  }

  async function handleDownload() {
    try {
      const res = await axios.get(endpoint, { params: yearParams, responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = fileName || "control-letter.pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoking at once can cancel the download in some browsers.
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      window.alert("הורדת הקובץ נכשלה — נסו שוב בעוד רגע");
    }
  }

  async function handleRemove() {
    setBusy(true);
    try {
      const res = await axios.delete(endpoint, { params: yearParams });
      onChange({ ...res.data, [`${kind}_letter_storage_key`]: null, [`${kind}_letter_file_name`]: null });
    } catch {
      /* non-fatal */
    } finally {
      setBusy(false);
    }
  }

  if (fileName) {
    return (
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={handleDownload}
          className="text-sm text-slate-700 hover:text-blue-600 underline decoration-dotted underline-offset-2 truncate max-w-[10rem]"
          title={fileName}
        >
          {fileName}
        </button>
        <LockHint message={lockedMessage}>
          <button
            type="button"
            onClick={handleRemove}
            disabled={busy || !!lockedMessage}
            aria-label={kind === "original" ? "הסר מכתב מקורי" : "הסר מכתב תשובה"}
            className="text-slate-300 hover:text-red-500 transition-colors text-xs leading-none disabled:opacity-40 disabled:pointer-events-none"
          >
            ✕
          </button>
        </LockHint>
      </div>
    );
  }

  return (
    <div className="flex justify-center">
      <input
        ref={inputRef}
        type="file"
        accept="application/pdf,.pdf"
        className="hidden"
        onChange={handleUpload}
      />
      <LockHint message={lockedMessage}>
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={busy || !!lockedMessage}
          aria-label={kind === "original" ? "הוסף מכתב מקורי" : "הוסף מכתב תשובה"}
          className="text-slate-400 hover:text-blue-600 transition-colors text-base leading-none disabled:opacity-40 disabled:pointer-events-none"
        >
          <span className="text-slate-400 text-lg font-light">+</span>
        </button>
      </LockHint>
    </div>
  );
}
