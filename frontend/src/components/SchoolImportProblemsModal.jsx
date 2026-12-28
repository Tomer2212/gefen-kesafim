import { useMemo, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../hooks/useFocusTrap";
import HourMinuteInput from "./HourMinuteInput";
import { SLOT_LABELS } from "./meetings/meetingCoordinatorSlots";
import { FOUNDED_YEAR_ERROR, foundedYearForApi, foundedYearInput, isValidFoundedYear } from "../constants/schoolProfileFields";
import { compareItems } from "./schoolImport/existingSchoolCompare";
import { ACCESS_PICK_ADVISORS, ACCESS_PICK_ALL, accessFromPicks } from "./schoolImport/schoolImportConfig";

// A "גישה" cell that isn't exactly a user may also mean one of the two words.
const ACCESS_WORD_PICKS = [
  { id: ACCESS_PICK_ALL, full_name: "כולם (כל המשתמשים)" },
  { id: ACCESS_PICK_ADVISORS, full_name: "היועצים המלווים של בית הספר" },
];

// Interactive resolution modal for the school Excel import. Mirrors the UX of
// MeetingImportProblemsModal: one card per problematic row, every problem must be
// resolved on the spot (or the row removed) before the import can run — the system
// never silently skips an unclear detail.

const COORDINATOR_ROLE_OPTIONS = [
  { value: "principal", label: "מנהל/ת" },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "finance_contact", label: "אחראי/ת כספים" },
];
const COORDINATOR_ROLE_OPTIONS_SHESHSHNATI = [
  { value: "principal", label: "מנהל/ת" },
  { value: "principal_chativa", label: 'מנהל/ת חט"ב' },
  { value: "secretary", label: "מנהלנ/ית" },
  { value: "secretary_chativa", label: 'מנהלנ/ית חט"ב' },
  { value: "finance_contact", label: "אחראי/ת כספים" },
  { value: "finance_contact_chativa", label: 'אחראי/ת כספים חט"ב' },
];
const COORDINATOR_NAME_FIELD = {
  principal: "principal_name", principal_chativa: "principal_chativa_name",
  secretary: "secretary_name", secretary_chativa: "secretary_chativa_name",
  finance_contact: "finance_contact_name", finance_contact_chativa: "finance_contact_chativa_name",
};
const FINANCE_SOFTWARE_OPTIONS = [
  { value: "kesafim2000", label: "כספים 2000" },
  { value: "payscool", label: "פייסקול" },
  { value: "schoolcash", label: "סקולקאש" },
  { value: "other", label: "אחר" },
];
const SKIP = "__skip__";
const normToken = (t) => String(t || "").replace(/\s+/g, " ").trim().toLowerCase();
const EMPTY = "__empty__"; // "leave this field empty" sentinel for select resolvers

// An unclear advisor name may stand for several advisors ("יוסי ודנה"): its answer is SKIP or a
// list of user ids (a single id string is read as a one-item list).
const pickedIds = (v) => (Array.isArray(v) ? v : (v && v !== SKIP ? [v] : []));
const isPickDone = (v) => v === SKIP || pickedIds(v).length > 0;

function AdvisorMultiPick({ idPrefix, label, value, candidates, allUsers, firstPlaceholder, skipLabel, skippedText, onChange, onToggleInvite, forAccess = false }) {
  if (value === SKIP) {
    return (
      <p className="text-xs text-emerald-800">
        {skippedText}{" "}
        <button type="button" onClick={() => onChange([])} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
      </p>
    );
  }
  const ids = pickedIds(value);
  const left = candidates.filter(u => !ids.includes(u.id));
  return (
    <div className="space-y-1.5">
      {ids.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {ids.map(id => (
            <span key={id} className="inline-flex items-center gap-1 text-xs bg-white border border-emerald-200 rounded-lg px-2 py-1">
              {userLabel(allUsers, id)}
              <button type="button" aria-label={`הסר את ${userLabel(allUsers, id)}`} onClick={() => onChange(ids.filter(x => x !== id))}
                className="text-slate-400 hover:text-red-600">×</button>
            </span>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={idPrefix} className="sr-only">{label}</label>
        <select id={idPrefix} value="" onChange={e => e.target.value && onChange([...ids, e.target.value])}
          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
          <option value="">{ids.length ? (forAccess ? "+ הוסף עוד..." : "+ הוסף עוד יועץ...") : firstPlaceholder}</option>
          {left.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
        </select>
        {ids.length === 0 && (
          <button type="button" onClick={() => onChange(SKIP)}
            className="text-xs px-2.5 py-1.5 rounded-lg font-medium text-slate-500 hover:bg-slate-100">
            {skipLabel}
          </button>
        )}
        {onToggleInvite && (
          <button type="button" onClick={onToggleInvite}
            className="text-xs px-2.5 py-1.5 rounded-lg font-medium text-blue-600 hover:bg-blue-50">
            הזמן משתמש חדש
          </button>
        )}
      </div>
      <p className="text-[11px] text-slate-500">{forAccess ? "אפשר לבחור כמה משתמשים, או \"כולם\" / \"היועצים המלווים\"." : "אפשר לבחור יותר מיועץ אחד — למשל כשבתא נכתבו כמה יועצים יחד."}</p>
    </div>
  );
}

function userLabel(list, id) {
  const u = list.find(x => x.id === id);
  return u ? (u.full_name || u.email || id) : id;
}

function InviteAdvisorForm({ onInvited, onCancel }) {
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);

  async function submit() {
    if (!email.trim() || !fullName.trim()) { setErr("יש למלא אימייל ושם מלא"); return; }
    setBusy(true); setErr(null);
    try {
      const body = { email: email.trim(), full_name: fullName.trim(), role: "advisor", work_phone: phone.replace(/\D/g, "").slice(0, 10) || null };
      const res = await axios.post("/schools/users/invite", body);
      onInvited({ id: res.data.user_id, full_name: fullName.trim(), email: email.trim(), work_phone: body.work_phone || "", role: "advisor", status: "pending" });
    } catch (e) {
      setErr(e?.response?.data?.detail ? String(e.response.data.detail) : "הזמנת המשתמש נכשלה");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="bg-white rounded-lg border border-amber-200 p-2.5 mt-1.5 space-y-2">
      <p className="text-[11px] font-semibold text-slate-600">הזמנת משתמש חדש</p>
      <div className="grid grid-cols-3 gap-2">
        <input aria-label="אימייל משתמש חדש" placeholder="אימייל" value={email} onChange={e => setEmail(e.target.value)}
          className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
        <input aria-label="שם מלא של משתמש חדש" placeholder="שם מלא" value={fullName} onChange={e => setFullName(e.target.value)}
          className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
        <input aria-label="טלפון של משתמש חדש" placeholder="טלפון (אופציונלי)" value={phone} onChange={e => setPhone(e.target.value)}
          className="text-xs border border-slate-300 rounded-lg px-2 py-1.5" />
      </div>
      {err && <p role="alert" className="text-xs text-red-600">{err}</p>}
      <div className="flex items-center gap-2">
        <button type="button" onClick={submit} disabled={busy}
          className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
          {busy ? "מזמין..." : "הזמן ובחר"}
        </button>
        <button type="button" onClick={onCancel} className="text-xs px-2.5 py-1.5 rounded-lg font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
      </div>
    </div>
  );
}

// `slotsFor(row, serviceType, stage)` → {requiredSlots, coordinators}: re-derives the meeting
// coordinator slots when the user picks a service type / accounts the file didn't give.
// `onBack` (optional): "חזרה" to the column mapping (answers given here are not kept).
// `isStaff` (owner/manager): may update an existing school's "פרטי ליווי" and advisors too.
// `canInviteUsers`: offers "הזמן משתמש חדש" next to an unrecognized advisor name.
export function SchoolImportProblemsModal({ rows, users, requiredTypesFor, slotsFor, autoConfirmDuplicates, isStaff = true, canInviteUsers = true, onCommit, onClose, onBack }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [sessionUsers, setSessionUsers] = useState([]);
  const [excluded, setExcluded] = useState(new Set());
  const [res, setRes] = useState({});
  const [inviteOpenKey, setInviteOpenKey] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const [crossColumn, setCrossColumn] = useState({}); // advisor group key -> also apply in the other advisor columns

  const allUsers = useMemo(() => [...(users || []), ...sessionUsers], [users, sessionUsers]);
  const compareCache = new Map(); // rowIndex -> compareItems(...), rebuilt on every render
  const reqFor = requiredTypesFor || (() => []);
  const problemRows = rows.filter(r => r.problems.length > 0);
  const okCount = rows.length - problemRows.length;

  // One draft {role, name} per missing coordination slot — a row can need more than one
  // (e.g. a six-year school with both גפן-תיכון and שוטף-חט"ב still unresolved).
  function coordinatorRoleOptions(row) {
    return effStage(row) === "sheshshnati" ? COORDINATOR_ROLE_OPTIONS_SHESHSHNATI : COORDINATOR_ROLE_OPTIONS;
  }
  function defaultCoordDraft(row, slot) {
    // If the slot's raw cell held a plain name (not an email/phone) that we could not match
    // to a contact role, prefill it as the name so the user only picks a role.
    const rawCoord = String(row.coordinatorRawBySlot?.[slot] || "").trim();
    const namePrefill = rawCoord && !rawCoord.includes("@") && !/^[\d\s\-()+.]+$/.test(rawCoord) ? rawCoord : "";
    // A role set as "ערך קבוע" in the mapping window is kept — only the contact's name is missing.
    return { role: (!rawCoord && row.fixedCoordinatorRoles?.[slot]) || "", name: namePrefill };
  }
  function defaultRes(row) {
    return {
      name: row.name || "", symbol: row.symbol || "",
      coordDrafts: {},  // slot -> {role, name}, only for slots in row.requiredSlots missing a coordinator
      financeSoftware: undefined, // undefined = not chosen; "" = leave empty; canonical = chosen
      fields: {},  // field key -> resolved value (select string / number|null / minutes|null / array)
      tokens: {},  // "tokens" fields (אמצעי הזמנה): "field|value" -> the option it means ("" = ignore it)
      drafts: {},  // field key -> working value before "אישור"
      picks: {}, adds: { gefen: [], current: [], district: [] },
      pending: [], // advisor types marked "טרם הוגדר" (schools.advisor_pending_types)
      // school_not_found-style: must explicitly confirm "update the existing school" before
      // this row can proceed — pre-confirmed in "ייבוא כבתי ספר לא פעילים" mode, where a
      // symbol match can only be an existing reference school (an active-client match is
      // filtered out entirely before rows ever reach this modal — see confirmImport).
      confirmUpdateDuplicate: !!autoConfirmDuplicates,
      updatePicks: {}, // compare item key -> bool (absent = the item's default)
    };
  }
  const getRes = (row) => res[row.rowIndex] || defaultRes(row);
  function patchRes(row, patch) {
    setRes(prev => {
      const cur = prev[row.rowIndex] || defaultRes(row);
      return { ...prev, [row.rowIndex]: { ...cur, ...patch } };
    });
  }
  const setPick = (row, k, v) => patchRes(row, { picks: { ...getRes(row).picks, [k]: v } });
  function getCoordDraft(row, slot) {
    return getRes(row).coordDrafts[slot] || defaultCoordDraft(row, slot);
  }
  function updateCoordDraft(row, slot, patch) {
    patchRes(row, { coordDrafts: { ...getRes(row).coordDrafts, [slot]: { ...getCoordDraft(row, slot), ...patch } } });
  }
  // Service type / accounts in effect: a value resolved in this modal wins over the parsed one.
  function effService(row) {
    const f = getRes(row).fields;
    return (f.service_type !== undefined ? f.service_type : row.yearAdmin.service_type) || null;
  }
  function effStage(row) {
    const f = getRes(row).fields;
    return (f.stage !== undefined ? f.stage : row.school?.stage) || null;
  }
  function slotInfo(row) {
    const svc = effService(row);
    const stage = effStage(row);
    if (!slotsFor || (svc === (row.yearAdmin.service_type || null) && stage === (row.school?.stage || null))) {
      return { requiredSlots: row.requiredSlots || [], coordinators: row.coordinators || {} };
    }
    return slotsFor(row, svc, stage);
  }
  function missingCoordSlots(row) {
    const info = slotInfo(row);
    return info.requiredSlots.filter(slot => !info.coordinators?.[slot]);
  }
  const addAdvisor = (row, t, id) => {
    if (!id) return;
    const cur = getRes(row);
    if (cur.adds[t].includes(id)) return;
    patchRes(row, { adds: { ...cur.adds, [t]: [...cur.adds[t], id] } });
  };
  const togglePending = (row, t) => {
    const cur = getRes(row).pending || [];
    patchRes(row, { pending: cur.includes(t) ? cur.filter(x => x !== t) : [...cur, t] });
  };
  const removeAdvisor = (row, t, id) => {
    const cur = getRes(row);
    patchRes(row, { adds: { ...cur.adds, [t]: cur.adds[t].filter(x => x !== id) } });
  };
  const setField = (row, field, val) => patchRes(row, { fields: { ...getRes(row).fields, [field]: val } });
  const clearField = (row, field) => patchRes(row, { fields: { ...getRes(row).fields, [field]: undefined } });
  const setDraft = (row, field, val) => patchRes(row, { drafts: { ...getRes(row).drafts, [field]: val } });
  function getDraft(row, fi) {
    const d = getRes(row).drafts;
    if (d && fi.field in d) return d[fi.field];
    if (fi.kind === "chips") return [...(fi.recognized || [])];
    if (fi.kind === "duration") return null;
    return "";
  }

  // A "tokens" field (אמצעי הזמנה): each value the file has that isn't one of the options is asked
  // once — the answer holds for every row with that value. undefined = some value still unanswered.
  const tokenKey = (fi, tok) => `${fi.field}|${normToken(tok)}`;
  function tokenResolution(row, fi) {
    const answers = getRes(row).tokens || {};
    if ((fi.unknown || []).some(tok => answers[tokenKey(fi, tok)] === undefined)) return undefined;
    const picked = (fi.unknown || []).map(tok => answers[tokenKey(fi, tok)]).filter(Boolean);
    const all = new Set([...(fi.recognized || []), ...picked]);
    const value = fi.options.map(o => o.value).filter(v => all.has(v));
    // A value answered "אחר" keeps its own wording as the free text ("עמותה" → "אחר — עמותה").
    const otherWords = (fi.unknown || []).filter(tok => answers[tokenKey(fi, tok)] === "other");
    const otherText = [row.yearAdmin?.[`${fi.field}_other_text`], ...otherWords].filter(Boolean).join(", ");
    return { value, otherText };
  }
  const setTokenAnswer = (members, key, value) =>
    patchMany(members, (cur) => ({ tokens: { ...(cur.tokens || {}), [key]: value } }));

  const advisorProblemList = (row) =>
    ["gefen", "current", "district", "access"].flatMap(t => (row.advisorProblems[t] || []).map((p, i) => ({ ...p, _key: `${t}::${i}` })));
  // The column a user name came from: "יועץ מלווה [type]", or "גישה" (its users ride on the same picks).
  const nameColumn = (t, label) => (t === "access" ? "גישה" : `יועץ מלווה ${label}`);

  function finalIds(row, t) {
    const r = getRes(row);
    const picks = Object.entries(r.picks)
      .filter(([k]) => k.startsWith(`${t}::`))
      .flatMap(([, v]) => pickedIds(v));
    return [...new Set([...(row.advisorBase[t] || []), ...picks, ...(r.adds[t] || [])])];
  }

  // Required advisor types recomputed live from whatever service type / client status
  // is currently in effect (a value resolved in this modal wins over the parsed one).
  function effRequiredTypes(row) {
    const f = getRes(row).fields;
    const status = f.client_status !== undefined ? f.client_status : row.yearAdmin.client_status;
    return reqFor(effService(row), status || null) || [];
  }
  const typeLabel = (t) => (t === "gefen" ? "גפן" : t === "current" ? "שוטף" : "מחוז");

  // ── "החל על כל המקומות": the same unclear value in several rows is answered once ──
  function patchMany(members, fn) {
    setRes(prev => {
      const next = { ...prev };
      for (const m of members) {
        const cur = next[m.row.rowIndex] || defaultRes(m.row);
        next[m.row.rowIndex] = { ...cur, ...fn(cur, m) };
      }
      return next;
    });
  }
  function buildGroups() {
    const adv = new Map(), fld = new Map(), fin = new Map(), crd = new Map(), req = new Map(), tok = new Map();
    const add = (map, key, base, member) => {
      if (!map.has(key)) map.set(key, { key, ...base, members: [] });
      map.get(key).members.push(member);
    };
    for (const row of problemRows) {
      if (excluded.has(row.rowIndex)) continue;
      for (const p of advisorProblemList(row)) {
        add(adv, `${p.kind}|${p.type}|${normToken(p.token)}`,
          { kind: p.kind, type: p.type, typeLabel: p.typeLabel, token: p.token, tokenKey: normToken(p.token), candidateIds: p.candidateIds },
          { row, pickKey: p._key });
      }
      for (const fi of (row.fieldIssues || [])) {
        if (fi.kind === "tokens") {
          for (const t of (fi.unknown || [])) add(tok, tokenKey(fi, t), { label: fi.label, token: t, options: fi.options }, { row });
          continue;
        }
        if (fi.kind !== "select" || !(fi.raw || fi.missing)) continue;
        // A value missing from the file (e.g. no service type) is grouped too — one answer for all.
        add(fld, `${fi.field}|${fi.missing ? "__missing__" : normToken(fi.raw)}`,
          { field: fi.field, label: fi.label, raw: fi.raw, missing: !!fi.missing, options: fi.options, allowEmpty: fi.allowEmpty }, { row });
      }
      // A required advisor type the file gave no advisor for (stable: from the file, not the answers).
      for (const t of effRequiredTypes(row)) {
        if ((row.advisorBase[t] || []).length === 0 && (row.advisorProblems[t] || []).length === 0) {
          add(req, t, { type: t }, { row });
        }
      }
      if (row.financeSoftwareIssue && row.financeSoftwareRaw) {
        add(fin, normToken(row.financeSoftwareRaw), { raw: row.financeSoftwareRaw }, { row });
      }
      for (const slot of missingCoordSlots(row)) {
        const raw = row.coordinatorRawBySlot?.[slot];
        if (raw) add(crd, normToken(raw), { raw }, { row, slot });
      }
    }
    const repeated = (map) => [...map.values()].filter(g => g.members.length >= 2);
    return { allAdvisor: [...adv.values()], advisor: repeated(adv), field: repeated(fld), finance: repeated(fin), coordinator: repeated(crd), required: repeated(req), tokens: repeated(tok) };
  }
  const groups = buildGroups();
  // The same name in the other advisor columns (e.g. "יוסקלה" also under יועץ מלווה שוטף).
  const otherColumnGroups = (g) => groups.allAdvisor.filter(o => o.kind === g.kind && o.tokenKey === g.tokenKey && o.type !== g.type
    && (o.type === "access") === (g.type === "access"));
  function advisorGroupMembers(g) {
    return crossColumn[g.key] ? [...g.members, ...otherColumnGroups(g).flatMap(o => o.members)] : g.members;
  }
  const commonValue = (values) => (values.length && values.every(v => v !== undefined && v !== "" && v === values[0]) ? values[0] : undefined);

  function rowUnresolved(row) {
    if (excluded.has(row.rowIndex)) return [];
    const r = getRes(row);
    const items = [];
    if (row.fileDuplicateRows && row.fileDuplicateRows.filter(m => !excluded.has(m.rowIndex)).length > 1) items.push("file_duplicate");
    if ((!row.name || !row.symbol) && !(r.name.trim() && r.symbol.trim())) items.push("identity");
    if (isLocked(row)) return ["duplicate_locked"];
    if (row.duplicateSymbol && !r.confirmUpdateDuplicate && compareFor(row).length > 0) items.push("duplicate_symbol");
    for (const slot of missingCoordSlots(row)) {
      const d = r.coordDrafts[slot];
      if (!(d && d.role && d.name.trim())) items.push(`coordinator:${slot}`);
    }
    if (row.financeSoftwareIssue && r.financeSoftware === undefined) items.push("finance_software");
    for (const fi of (row.fieldIssues || [])) {
      if (fi.kind === "tokens" ? tokenResolution(row, fi) === undefined : r.fields[fi.field] === undefined) items.push(`field:${fi.field}`);
    }
    for (const p of advisorProblemList(row)) {
      if (!isPickDone(r.picks[p._key])) items.push(p._key);
    }
    for (const t of effRequiredTypes(row)) {
      if (finalIds(row, t).length === 0 && !(r.pending || []).includes(t)) items.push(`req::${t}`);
    }
    return items;
  }

  const remainingRows = problemRows.filter(r => rowUnresolved(r).length > 0);
  const allClear = remainingRows.length === 0;
  const includedCount = rows.length - excluded.size;

  const unresolvedDuplicateRows = problemRows.filter(row =>
    !excluded.has(row.rowIndex) && row.duplicateSymbol && !isLocked(row)
    && !getRes(row).confirmUpdateDuplicate && compareFor(row).length > 0
  );
  const lockedRows = problemRows.filter(row => !excluded.has(row.rowIndex) && isLocked(row));
  function confirmAllDuplicates() {
    unresolvedDuplicateRows.forEach(row => patchRes(row, { confirmUpdateDuplicate: true }));
  }
  function excludeRows(list) {
    setExcluded(prev => {
      const next = new Set(prev);
      list.forEach(row => next.add(row.rowIndex));
      return next;
    });
  }
  const excludeAllDuplicates = () => excludeRows(unresolvedDuplicateRows);

  // A symbol repeated in the file: keep this row, remove the others with the same symbol.
  function keepOnlyThisRow(row) {
    setExcluded(prev => {
      const next = new Set(prev);
      for (const m of row.fileDuplicateRows || []) {
        if (m.rowIndex === row.rowIndex) next.delete(m.rowIndex);
        else next.add(m.rowIndex);
      }
      return next;
    });
  }

  function toggleExcluded(rowIndex) {
    setExcluded(prev => {
      const next = new Set(prev);
      next.has(rowIndex) ? next.delete(rowIndex) : next.add(rowIndex);
      return next;
    });
  }

  // What the row would save, with every answer given in this window applied.
  function buildFinal(row) {
    const r = getRes(row);
    const school = { ...row.school };
    const yearAdmin = { ...row.yearAdmin };
    if (!row.name || !row.symbol) { school.name = r.name.trim(); school.symbol = r.symbol.trim(); }
    if (row.financeSoftwareIssue) {
      school.finance_software = r.financeSoftware ?? "";
      // "אחר" keeps the file's unrecognized text as the free-text software name.
      if (school.finance_software === "other") school.finance_software_other_text = (row.financeSoftwareRaw || "").trim();
    }
    for (const fi of (row.fieldIssues || [])) {
      if (fi.kind === "tokens") {
        const res = tokenResolution(row, fi);
        if (!res) continue;
        const bucket = fi.target === "yearAdmin" ? yearAdmin : school;
        bucket[fi.field] = res.value;
        if (res.value.includes("other") && res.otherText) bucket[`${fi.field}_other_text`] = res.otherText;
        else delete bucket[`${fi.field}_other_text`];
        continue;
      }
      const val = r.fields[fi.field];
      if (val === undefined) continue;
      (fi.target === "yearAdmin" ? yearAdmin : school)[fi.field] = val;
    }
    // Fill in any still-missing slots from this row's drafts, writing the manually-typed
    // name into the corresponding contact field too (a slot resolved automatically from
    // the file already has its name field populated — only manual drafts need this).
    const info = slotInfo(row);
    const coordinators = { ...(info.coordinators || {}) };
    for (const slot of missingCoordSlots(row)) {
      const d = r.coordDrafts[slot];
      if (d?.role && d.name?.trim()) {
        coordinators[slot] = d.role;
        const nameField = COORDINATOR_NAME_FIELD[d.role];
        if (nameField) school[nameField] = d.name.trim();
      }
    }
    school.meeting_coordinators = coordinators;
    school.meeting_coordinator = Object.values(coordinators).find(Boolean) || null;
    const pendingTypes = (r.pending || []).filter(t => finalIds(row, t).length === 0);
    if (pendingTypes.length) school.advisor_pending_types = pendingTypes;
    return {
      requiredSlots: info.requiredSlots,
      final: {
        school,
        yearAdmin,
        advisorIdsByType: {
          gefen: finalIds(row, "gefen"),
          current: finalIds(row, "current"),
          district: finalIds(row, "district"),
        },
        access: accessFromPicks(row.access, finalIds(row, "access")),
        generalNotes: row.generalNotes,
      },
    };
  }

  // ── A school that already exists: "עכשיו בכרטיס ↔ בקובץ" ──
  function isLocked(row) {
    return !!row.duplicateSymbol && (row.duplicateSymbol.noAccess || !row.duplicateSymbol.editMode);
  }
  function compareFor(row) {
    const dup = row.duplicateSymbol;
    if (!dup || isLocked(row)) return [];
    if (!compareCache.has(row.rowIndex)) {
      compareCache.set(row.rowIndex, compareItems(buildFinal(row).final, dup.current, { isStaff, editMode: dup.editMode, users: allUsers }));
    }
    return compareCache.get(row.rowIndex);
  }
  // Every field that differs in the not-yet-decided rows — ticked / unticked in all of them at once
  // (e.g. a new principal phone in 300 schools), instead of row by row.
  function bulkFields() {
    const byKey = new Map();
    for (const row of unresolvedDuplicateRows) {
      for (const item of compareFor(row)) {
        if (item.locked) continue;
        if (!byKey.has(item.key)) byKey.set(item.key, { key: item.key, label: item.label, rows: [] });
        byKey.get(item.key).rows.push({ row, item });
      }
    }
    return [...byKey.values()];
  }
  function setPickedInRows(entries, on) {
    setRes(prev => {
      const next = { ...prev };
      for (const { row, item } of entries) {
        const cur = next[row.rowIndex] || defaultRes(row);
        next[row.rowIndex] = { ...cur, updatePicks: { ...cur.updatePicks, [item.key]: on } };
      }
      return next;
    });
  }
  function isPicked(row, item) {
    const v = getRes(row).updatePicks?.[item.key];
    return !item.locked && (v === undefined ? item.defaultOn : v);
  }
  function setPicked(row, key, on) {
    patchRes(row, { updatePicks: { ...getRes(row).updatePicks, [key]: on } });
  }

  function handleSubmit() {
    setSubmitting(true);
    setSubmitError(null);
    try {
      const commitRows = rows
        .filter(row => !excluded.has(row.rowIndex))
        .map(row => {
          const built = buildFinal(row);
          const dup = row.duplicateSymbol;
          if (dup) {
            Object.assign(built.final, {
              existingSchoolId: dup.id, editMode: dup.editMode, current: dup.current,
              updateItems: compareFor(row).filter(item => isPicked(row, item)).map(item => item.key),
            });
          }
          return { ...row, ...built };
        });
      onCommit(commitRows);
    } catch (e) {
      setSubmitError("אירעה שגיאה בהכנת הנתונים לייבוא");
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[75] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="school-import-problems-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl max-h-[85vh] flex flex-col">
        <div className="px-6 py-4 border-b border-slate-100">
          <h2 id="school-import-problems-title" className="font-bold text-slate-800 text-lg">בדיקת שורות לייבוא</h2>
          <p className="text-sm text-slate-600 mt-1">יש לטפל בכל פרט שלא זוהה בוודאות לפני שניתן להריץ את הייבוא.</p>
        </div>

        <div className="overflow-y-auto flex-1 px-6 py-4 space-y-2.5 text-sm">
          <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">מוכן לייבוא ללא בעיות: {okCount} שורות</p>
          {allClear && problemRows.length > 0 && (
            <p className="text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">כל הבעיות טופלו או שהשורות הוסרו — ניתן להמשיך ✓</p>
          )}
          {!allClear && (
            <p className="text-slate-600">נותרו <b className="text-slate-800">{remainingRows.length}</b> שורות עם בעיות לטיפול.</p>
          )}

          {lockedRows.length > 1 && (
            <div className="border border-slate-200 bg-slate-50 rounded-xl p-3 space-y-2">
              <p className="text-xs text-slate-700">
                {lockedRows.length} שורות של בתי ספר שכבר קיימים במערכת, ואין לך אפשרות לעדכן אותם — אפשר להסיר את כולן בבת אחת:
              </p>
              <button type="button" onClick={() => excludeRows(lockedRows)}
                className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 hover:bg-white">
                הסר את כולן מהייבוא ({lockedRows.length})
              </button>
            </div>
          )}

          {unresolvedDuplicateRows.length > 0 && (
            <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 space-y-2">
              <p className="text-xs text-amber-800">
                {unresolvedDuplicateRows.length} שורות עם סמל מוסד שכבר קיים במערכת — אפשר לטפל בכולן בבת אחת:
              </p>
              {(() => {
                const fields = bulkFields();
                if (fields.length === 0) return null;
                return (
                  <fieldset className="bg-white/70 rounded-lg border border-amber-100 p-2.5">
                    <legend className="text-xs text-slate-700 px-1">אילו פרטים לעדכן בכל בתי הספר האלה?</legend>
                    <p className="text-[11px] text-slate-500 mb-1.5">
                      מסומן מראש רק שדה שריק בכרטיס. סימון כאן חל על כל השורות שבהן השדה שונה; אפשר עדיין לשנות שורה מסוימת למטה.
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1">
                      {fields.map(f => {
                        const pickedRows = f.rows.filter(({ row, item }) => isPicked(row, item)).length;
                        const all = pickedRows === f.rows.length;
                        const id = `imp-bulk-${f.key}`;
                        return (
                          <div key={f.key} className="flex items-center gap-2 text-xs">
                            <input id={id} type="checkbox" checked={all} className="accent-blue-600"
                              ref={el => { if (el) el.indeterminate = pickedRows > 0 && !all; }}
                              onChange={() => setPickedInRows(f.rows, !all)} />
                            <label htmlFor={id} className="text-slate-700">
                              {f.label} <span className="text-slate-400">({pickedRows} מתוך {f.rows.length})</span>
                            </label>
                          </div>
                        );
                      })}
                    </div>
                  </fieldset>
                );
              })()}
              <div className="flex items-center gap-2 flex-wrap">
                <button type="button" onClick={confirmAllDuplicates}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                  עדכן בכולם את השדות המסומנים ({unresolvedDuplicateRows.length})
                </button>
                <button type="button" onClick={excludeAllDuplicates}
                  className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 hover:bg-slate-50">
                  דלג על כל ההתנגשויות ({unresolvedDuplicateRows.length})
                </button>
              </div>
            </div>
          )}

          {(groups.advisor.length + groups.field.length + groups.finance.length + groups.coordinator.length + groups.required.length + groups.tokens.length) > 0 && (
            <div className="border border-blue-200 bg-blue-50/50 rounded-xl p-3 space-y-2.5">
              <div>
                <p className="text-sm font-semibold text-slate-800">ערכים שחוזרים בכמה שורות</p>
                <p className="text-xs text-slate-600">תשובה כאן חלה על כל השורות שבהן הערך מופיע. אפשר עדיין לשנות שורה מסוימת בכרטיס שלה למטה.</p>
              </div>

              {groups.advisor.map((g, gi) => {
                const members = advisorGroupMembers(g);
                const pickKeyOf = (v) => (v === SKIP ? SKIP : JSON.stringify([...pickedIds(v)].sort()));
                const memberValues = members.map(m => getRes(m.row).picks[m.pickKey]);
                const same = memberValues.every(v => pickKeyOf(v) === pickKeyOf(memberValues[0]));
                const value = same ? memberValues[0] : [];
                const chosen = same && isPickDone(value);
                const mixed = !same && memberValues.some(isPickDone);
                const others = otherColumnGroups(g);
                const othersCount = others.reduce((n, o) => n + o.members.length, 0);
                const candidates = g.kind === "advisor_ambiguous" && g.candidateIds?.length ? allUsers.filter(u => g.candidateIds.includes(u.id))
                  : g.type === "access" ? [...ACCESS_WORD_PICKS, ...allUsers] : allUsers;
                const inviteKey = `group:${g.key}`;
                const apply = (value) => patchMany(members, (cur, m) => ({ picks: { ...cur.picks, [m.pickKey]: value } }));
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${chosen ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      {g.kind === "advisor_ambiguous"
                        ? <>בעמודה <b>{nameColumn(g.type, g.typeLabel)}</b> השם <b>"{g.token}"</b> תואם לכמה משתמשים במערכת ({g.members.length} שורות). לאיזה משתמש התכוונת?</>
                        : <>בעמודה <b>{nameColumn(g.type, g.typeLabel)}</b> השם <b>"{g.token}"</b> לא תואם לאף משתמש במערכת ({g.members.length} שורות). לאיזה משתמש לשייך את השם הזה?</>}
                    </p>
                    {others.length > 0 && (
                      <label className="flex items-center gap-1.5 text-xs text-slate-600 cursor-pointer">
                        <input type="checkbox" checked={!!crossColumn[g.key]} className="accent-blue-600"
                          onChange={e => setCrossColumn(prev => ({ ...prev, [g.key]: e.target.checked }))} />
                        החל גם על השם הזה בעמודות {others.map(o => nameColumn(o.type, o.typeLabel)).join(", ")} ({othersCount} שורות)
                      </label>
                    )}
                    {chosen && value !== SKIP && (
                      <p className="text-xs text-emerald-800">יחול על כל {members.length} השורות:</p>
                    )}
                    {mixed && (
                      <p className="text-[11px] text-amber-700">בחלק מהשורות כבר נבחרו יועצים אחרים — בחירה כאן תחליף אותם בכל השורות.</p>
                    )}
                    <AdvisorMultiPick
                      idPrefix={`imp-grp-${gi}`} label={`שייך את "${g.token}" בכל השורות`}
                      value={value} candidates={candidates} allUsers={[...ACCESS_WORD_PICKS, ...allUsers]} forAccess={g.type === "access" && g.kind !== "advisor_ambiguous"}
                      firstPlaceholder={`שייך בכל ${members.length} השורות ל...`}
                      skipLabel="דלג על השיוך בכל השורות" skippedText={`דילוג על השיוך ב-${members.length} שורות`}
                      onChange={apply}
                      onToggleInvite={canInviteUsers ? () => setInviteOpenKey(inviteOpenKey === inviteKey ? null : inviteKey) : undefined}
                    />
                    {inviteOpenKey === inviteKey && value !== SKIP && (
                      <InviteAdvisorForm
                        onInvited={(u) => { setSessionUsers(prev => [...prev, u]); apply([...pickedIds(value), u.id]); setInviteOpenKey(null); }}
                        onCancel={() => setInviteOpenKey(null)}
                      />
                    )}
                  </div>
                );
              })}

              {groups.field.map((g, gi) => {
                const chosen = commonValue(g.members.map(m => getRes(m.row).fields[g.field]));
                const allEmpty = g.members.every(m => getRes(m.row).fields[g.field] === "");
                const done = chosen !== undefined || allEmpty;
                const apply = (value) => patchMany(g.members, (cur) => ({ fields: { ...cur.fields, [g.field]: value } }));
                const shown = allEmpty ? "ריק" : (g.options.find(o => o.value === chosen)?.label || chosen);
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      {g.missing
                        ? <>בעמודה <b>{g.label}</b> חסר ערך ב-{g.members.length} שורות. מה לבחור?</>
                        : <>בעמודה <b>{g.label}</b> הערך <b>"{g.raw}"</b> לא זוהה ({g.members.length} שורות). למה הכוונה?</>}
                    </p>
                    {done ? (
                      <p className="text-xs text-emerald-800">
                        נבחר: {shown} ב-{g.members.length} שורות{" "}
                        <button type="button" onClick={() => apply(undefined)} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
                      </p>
                    ) : (
                      <>
                        <label htmlFor={`imp-grpf-${gi}`} className="sr-only">{g.label} בכל השורות</label>
                        <select id={`imp-grpf-${gi}`} value="" onChange={e => { if (e.target.value !== "") apply(e.target.value === EMPTY ? "" : e.target.value); }}
                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                          <option value="">{`בחר — יחול על ${g.members.length} השורות...`}</option>
                          {g.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          {g.allowEmpty && <option value={EMPTY}>השאר ריק</option>}
                        </select>
                      </>
                    )}
                  </div>
                );
              })}

              {groups.tokens.map((g, gi) => {
                const answers = g.members.map(m => (getRes(m.row).tokens || {})[g.key]);
                const chosen = commonValue(answers.map(a => (a === "" ? EMPTY : a)));
                const done = chosen !== undefined;
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      בעמודה <b>{g.label}</b> הערך <b>"{g.token}"</b> לא זוהה ({g.members.length} שורות). למה הכוונה?
                    </p>
                    {done ? (
                      <p className="text-xs text-emerald-800">
                        נבחר: {chosen === EMPTY ? "התעלם מהערך" : g.options.find(o => o.value === chosen)?.label} ב-{g.members.length} שורות{" "}
                        <button type="button" onClick={() => setTokenAnswer(g.members, g.key, undefined)} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
                      </p>
                    ) : (
                      <>
                        <label htmlFor={`imp-grptok-${gi}`} className="sr-only">{g.label} — "{g.token}" בכל השורות</label>
                        <select id={`imp-grptok-${gi}`} value="" onChange={e => { if (e.target.value !== "") setTokenAnswer(g.members, g.key, e.target.value === EMPTY ? "" : e.target.value); }}
                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                          <option value="">{`בחר — יחול על ${g.members.length} השורות...`}</option>
                          {g.options.map(o => <option key={o.value} value={o.value}>{o.value === "other" ? `אחר (הפירוט יהיה "${g.token}")` : o.label}</option>)}
                          <option value={EMPTY}>התעלם מהערך</option>
                        </select>
                      </>
                    )}
                  </div>
                );
              })}

              {groups.required.map((g, gi) => {
                const values = g.members.map(m => {
                  const r = getRes(m.row);
                  return (r.adds[g.type] || []).length === 0 && (r.pending || []).includes(g.type) ? SKIP : (r.adds[g.type] || []);
                });
                const keyOf = (v) => (v === SKIP ? SKIP : JSON.stringify([...pickedIds(v)].sort()));
                const same = values.every(v => keyOf(v) === keyOf(values[0]));
                const value = same ? values[0] : [];
                const done = same && isPickDone(value);
                const inviteKey = `req:${g.type}`;
                const apply = (v) => patchMany(g.members, (cur) => (v === SKIP
                  ? { adds: { ...cur.adds, [g.type]: [] }, pending: [...new Set([...(cur.pending || []), g.type])] }
                  : { adds: { ...cur.adds, [g.type]: pickedIds(v) }, pending: (cur.pending || []).filter(x => x !== g.type) }));
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      ב-{g.members.length} שורות חסר <b>יועץ מלווה {typeLabel(g.type)}</b>, שנדרש לפי סוג השירות. מי היועץ?
                    </p>
                    {!same && values.some(isPickDone) && (
                      <p className="text-[11px] text-amber-700">בחלק מהשורות כבר נבחר משהו אחר — בחירה כאן תחליף אותו בכל השורות.</p>
                    )}
                    <AdvisorMultiPick
                      idPrefix={`imp-grpreq-${gi}`} label={`יועץ מלווה ${typeLabel(g.type)} בכל השורות`}
                      value={value} candidates={allUsers} allUsers={allUsers}
                      firstPlaceholder={`בחר יועץ — יחול על ${g.members.length} השורות...`}
                      skipLabel="טרם הוגדר — בכל השורות" skippedText={`סומן "טרם הוגדר" ב-${g.members.length} שורות`}
                      onChange={apply}
                      onToggleInvite={canInviteUsers ? () => setInviteOpenKey(inviteOpenKey === inviteKey ? null : inviteKey) : undefined}
                    />
                    {value === SKIP && (
                      <p className="text-[11px] text-orange-700">בתי הספר יישמרו בלי יועץ מלווה {typeLabel(g.type)}. עד שיוגדר יועץ הם לא יקבלו קישור לקביעת פגישה, והמנהלים יקבלו עליהם תזכורת יומית.</p>
                    )}
                    {inviteOpenKey === inviteKey && value !== SKIP && (
                      <InviteAdvisorForm
                        onInvited={(u) => { setSessionUsers(prev => [...prev, u]); apply([...pickedIds(value), u.id]); setInviteOpenKey(null); }}
                        onCancel={() => setInviteOpenKey(null)}
                      />
                    )}
                  </div>
                );
              })}

              {groups.finance.map((g, gi) => {
                const values = g.members.map(m => getRes(m.row).financeSoftware);
                const done = values.every(v => v !== undefined) && values.every(v => v === values[0]);
                const apply = (value) => patchMany(g.members, () => ({ financeSoftware: value }));
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      בעמודה <b>תוכנת כספים</b> הערך <b>"{g.raw}"</b> לא זוהה ({g.members.length} שורות). לאיזו תוכנה הכוונה?
                    </p>
                    {done ? (
                      <p className="text-xs text-emerald-800">
                        נבחר: {values[0] === "" ? "ללא תוכנת כספים" : FINANCE_SOFTWARE_OPTIONS.find(o => o.value === values[0])?.label} ב-{g.members.length} שורות{" "}
                        <button type="button" onClick={() => apply(undefined)} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
                      </p>
                    ) : (
                      <>
                        <label htmlFor={`imp-grpfin-${gi}`} className="sr-only">תוכנת כספים בכל השורות</label>
                        <select id={`imp-grpfin-${gi}`} value="" onChange={e => { if (e.target.value) apply(e.target.value === EMPTY ? "" : e.target.value); }}
                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                          <option value="">{`בחר — יחול על ${g.members.length} השורות...`}</option>
                          {FINANCE_SOFTWARE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          <option value={EMPTY}>ללא תוכנת כספים (השאר ריק)</option>
                        </select>
                      </>
                    )}
                  </div>
                );
              })}

              {groups.coordinator.map((g, gi) => {
                const roles = g.members.map(m => getRes(m.row).coordDrafts[m.slot]?.role || "");
                const chosenRole = commonValue(roles);
                const sixYearOnly = g.members.every(m => effStage(m.row) === "sheshshnati");
                const options = sixYearOnly ? COORDINATOR_ROLE_OPTIONS_SHESHSHNATI : COORDINATOR_ROLE_OPTIONS;
                const apply = (role) => patchMany(g.members, (cur, m) => {
                  const draft = cur.coordDrafts[m.slot] || defaultCoordDraft(m.row, m.slot);
                  const knownName = role ? (m.row.contactView?.[COORDINATOR_NAME_FIELD[role]] || "") : "";
                  return { coordDrafts: { ...cur.coordDrafts, [m.slot]: { ...draft, role, name: knownName || draft.name } } };
                });
                return (
                  <div key={g.key} className={`rounded-lg border p-2.5 space-y-1.5 ${chosenRole ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                    <p className="text-xs text-slate-700">
                      בעמודות <b>מתאם פגישות</b> הערך <b>"{g.raw}"</b> לא זוהה כאיש קשר ({g.members.length} שורות). מה התפקיד שלו?
                    </p>
                    {chosenRole ? (
                      <p className="text-xs text-emerald-800">
                        נבחר: {options.find(o => o.value === chosenRole)?.label || chosenRole} ב-{g.members.length} שורות{" "}
                        <button type="button" onClick={() => apply("")} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
                      </p>
                    ) : (
                      <>
                        <label htmlFor={`imp-grpc-${gi}`} className="sr-only">תפקיד בכל השורות</label>
                        <select id={`imp-grpc-${gi}`} value="" onChange={e => e.target.value && apply(e.target.value)}
                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                          <option value="">{`בחר תפקיד — יחול על ${g.members.length} השורות...`}</option>
                          {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                        </select>
                      </>
                    )}
                    {chosenRole && g.members.some(m => !(getRes(m.row).coordDrafts[m.slot]?.name || "").trim()) && (
                      <p className="text-[11px] text-amber-700">בחלק מהשורות חסר שם לאיש הקשר — יש להשלים אותו בכרטיס השורה למטה.</p>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {problemRows.map(row => {
            const isExcluded = excluded.has(row.rowIndex);
            const isRowClear = isExcluded || rowUnresolved(row).length === 0;
            const r = getRes(row);
            const needIdentity = !row.name || !row.symbol;
            const needFinance = !!row.financeSoftwareIssue;
            const financeSelectValue = r.financeSoftware === undefined ? "" : r.financeSoftware === "" ? EMPTY : r.financeSoftware;
            return (
              <div key={row.rowIndex} className={`border rounded-xl p-3 ${isExcluded ? "border-slate-100 bg-slate-50 opacity-60" : isRowClear ? "border-emerald-200 bg-emerald-50/40" : "border-amber-200 bg-amber-50/40"}`}>
                <div className="flex items-center justify-between gap-2 mb-2">
                  <span className="flex items-center gap-2 text-sm">
                    <span aria-hidden="true" className={`inline-flex items-center justify-center w-5 h-5 rounded-full text-xs font-bold ${isRowClear ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-600"}`}>
                      {isRowClear ? "✓" : "✕"}
                    </span>
                    <b className="text-slate-800">שורה {row.excelRow}</b>
                    <span className="text-slate-400 text-xs">
                      {(r.name || row.name || "ללא שם")} {(r.symbol || row.symbol) ? `(סמל ${r.symbol || row.symbol})` : ""}
                    </span>
                  </span>
                  <button type="button" onClick={() => toggleExcluded(row.rowIndex)} className="text-xs text-slate-400 hover:text-red-600">
                    {isExcluded ? "בטל הסרה" : "הסר שורה"}
                  </button>
                </div>

                {!isExcluded && (
                  <div className="space-y-2">
                    {row.fileDuplicateRows && (() => {
                      const others = row.fileDuplicateRows.filter(m => m.rowIndex !== row.rowIndex);
                      const onlyThis = others.every(m => excluded.has(m.rowIndex));
                      return onlyThis ? (
                        <div className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                          <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                          <span className="text-xs text-emerald-800">
                            מבין השורות עם סמל {row.symbol}, רק השורה הזו תיובא. {others.length === 1 ? "שורה" : "שורות"} {others.map(m => m.excelRow).join(", ")} {others.length === 1 ? "הוסרה" : "הוסרו"} מהייבוא.
                          </span>
                        </div>
                      ) : (
                        <div className="bg-white rounded-lg border border-amber-100 p-2.5 space-y-1.5">
                          <p className="text-xs text-slate-700">
                            <b>סמל מוסד {row.symbol} מופיע בקובץ יותר מפעם אחת</b> — גם {others.length === 1 ? "בשורה" : "בשורות"}{" "}
                            {others.map(m => `${m.excelRow}${m.name ? ` (${m.name})` : ""}`).join(", ")}. איזו שורה לייבא?
                          </p>
                          <p className="text-[11px] text-slate-500">לכל סמל מוסד נשמר כרטיס אחד בלבד. השורות האחרות עם הסמל הזה יוסרו מהייבוא (אפשר להחזיר אותן ב"בטל הסרה").</p>
                          <button type="button" onClick={() => keepOnlyThisRow(row)}
                            className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                            ייבא את השורה הזו (שורה {row.excelRow})
                          </button>
                        </div>
                      );
                    })()}

                    {row.duplicateSymbol && isLocked(row) && (
                      <div role="alert" className="bg-white rounded-lg border border-slate-200 p-2.5 space-y-1.5">
                        <p className="text-xs text-slate-700">
                          {row.duplicateSymbol.noAccess
                            ? <><b>בית הספר עם סמל {row.symbol} כבר קיים במערכת, ואין לך גישה אליו.</b> כדי לעדכן אותו — פנו למנהל.</>
                            : <><b>בית הספר {row.duplicateSymbol.name} כבר קיים במערכת</b>, ואין לך הרשאה לעדכן או לבקש לעדכן בתי ספר קיימים.</>}
                        </p>
                        <button type="button" onClick={() => toggleExcluded(row.rowIndex)}
                          className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 hover:bg-slate-50">
                          הסר את השורה מהייבוא
                        </button>
                      </div>
                    )}

                    {row.duplicateSymbol && !isLocked(row) && (() => {
                      const dup = row.duplicateSymbol;
                      const items = compareFor(row);
                      const pickedCount = items.filter(item => isPicked(row, item)).length;
                      const where = dup.status === "pending_deletion" ? " (בסל מחזור)" : "";
                      if (items.length === 0) {
                        return (
                          <div className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                            <span aria-hidden="true" className="text-emerald-600 text-xs font-bold">✓</span>
                            <span className="text-xs text-emerald-800">{dup.name}{where} כבר קיים במערכת, וכל הפרטים בקובץ כבר זהים לכרטיס שלו — אין מה לעדכן.</span>
                          </div>
                        );
                      }
                      return (
                        <div className={`rounded-lg border p-2.5 space-y-2 ${r.confirmUpdateDuplicate ? "bg-emerald-50/60 border-emerald-200" : "bg-white border-amber-100"}`}>
                          <p className="text-xs text-slate-700">
                            <b>בית הספר {dup.name}{where} כבר קיים במערכת.</b> סמנו אילו פרטים לעדכן לפי הקובץ — מה שלא מסומן נשאר כמו שהוא בכרטיס.
                          </p>
                          {dup.editMode === "request" && (
                            <p className="text-[11px] text-slate-500">אין לך הרשאה לערוך את בית הספר ישירות, ולכן הפרטים המסומנים יישלחו כבקשת עדכון, ויתעדכנו רק אחרי שמנהל יאשר אותם.</p>
                          )}
                          <table className="w-full text-xs border-collapse">
                            <caption className="sr-only">השוואה בין הכרטיס הקיים לבין הקובץ — {dup.name}</caption>
                            <thead>
                              <tr className="text-slate-500">
                                <th scope="col" className="w-8 py-1 font-medium"><span className="sr-only">לעדכן?</span></th>
                                <th scope="col" className="text-right py-1 font-medium">שדה</th>
                                <th scope="col" className="text-right py-1 font-medium">עכשיו בכרטיס</th>
                                <th scope="col" className="text-right py-1 font-medium">בקובץ</th>
                              </tr>
                            </thead>
                            <tbody>
                              {items.map(item => {
                                const id = `imp-upd-${row.rowIndex}-${item.key}`;
                                return (
                                  <tr key={item.key} className="border-t border-slate-100 align-top" title={item.locked || undefined}>
                                    <td className="py-1.5 text-center">
                                      <input id={id} type="checkbox" checked={isPicked(row, item)} disabled={!!item.locked}
                                        onChange={e => setPicked(row, item.key, e.target.checked)} className="accent-blue-600" />
                                    </td>
                                    <td className="py-1.5 pe-2">
                                      <label htmlFor={id} className={item.locked ? "text-slate-400" : "text-slate-700"}>{item.label}</label>
                                      {item.locked && <p className="text-[11px] text-slate-400">{item.locked}</p>}
                                    </td>
                                    <td className="py-1.5 pe-2 text-slate-500 break-words">{item.currentText || <span className="text-slate-300">ריק</span>}</td>
                                    <td className="py-1.5 text-slate-800 break-words">{item.fileText}</td>
                                  </tr>
                                );
                              })}
                            </tbody>
                          </table>
                          {r.confirmUpdateDuplicate ? (
                            <p className="text-xs text-emerald-800">
                              ✓ {pickedCount === 0 ? "לא יעודכן כלום — בית הספר נשאר כמו שהוא" : `${dup.editMode === "request" ? "תישלח בקשת עדכון ל" : "יעודכנו "}${pickedCount} פרטים`}{" "}
                              <button type="button" onClick={() => patchRes(row, { confirmUpdateDuplicate: false })} className="text-slate-400 hover:text-slate-700 underline">שנה</button>
                            </p>
                          ) : (
                            <div className="flex items-center gap-2 flex-wrap">
                              <button type="button" onClick={() => patchRes(row, { confirmUpdateDuplicate: true })}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">
                                {pickedCount === 0 ? "אל תעדכן כלום" : `עדכן את ${pickedCount} הפרטים המסומנים`}
                              </button>
                              <button type="button" onClick={() => toggleExcluded(row.rowIndex)}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium border border-slate-300 text-slate-600 hover:bg-slate-50">
                                הסר את השורה מהייבוא
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })()}

                    {needIdentity && (
                      <div className="bg-white rounded-lg border border-amber-100 p-2.5 space-y-1.5">
                        <p className="text-xs text-slate-700"><b>חסר שם בית ספר או סמל מוסד</b></p>
                        {row.fillFromDirectory && row.symbol && row.directoryMatch === "not_in_directory" && (
                          <p className="text-[11px] text-slate-500">סמל המוסד {row.symbol} לא נמצא במאגר בתי הספר, ולכן אי אפשר להשלים ממנו את הפרטים. יש להזין שם, לתקן את הסמל או להסיר את השורה.</p>
                        )}
                        <div className="grid grid-cols-2 gap-2">
                          <div>
                            <label htmlFor={`imp-name-${row.rowIndex}`} className="text-[11px] text-slate-500 block mb-0.5">שם מוסד</label>
                            <input id={`imp-name-${row.rowIndex}`} value={r.name} onChange={e => patchRes(row, { name: e.target.value })}
                              className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
                          </div>
                          <div>
                            <label htmlFor={`imp-symbol-${row.rowIndex}`} className="text-[11px] text-slate-500 block mb-0.5">סמל מוסד</label>
                            <input id={`imp-symbol-${row.rowIndex}`} value={r.symbol} onChange={e => patchRes(row, { symbol: e.target.value })}
                              className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
                          </div>
                        </div>
                      </div>
                    )}

                    {missingCoordSlots(row).map(slot => {
                      const draft = getCoordDraft(row, slot);
                      return (
                        <div key={slot} className="bg-white rounded-lg border border-amber-100 p-2.5 space-y-1.5">
                          <p className="text-xs text-slate-700">
                            <b>מתאם/ת פגישות ({SLOT_LABELS[slot] || slot}) לא זוהה</b>
                            {row.coordinatorRawBySlot?.[slot] ? <span className="text-slate-400"> — בקובץ: "{row.coordinatorRawBySlot[slot]}"</span> : null}
                          </p>
                          <div className="grid grid-cols-2 gap-2">
                            <div>
                              <label htmlFor={`imp-coordrole-${row.rowIndex}-${slot}`} className="text-[11px] text-slate-500 block mb-0.5">תפקיד</label>
                              <select id={`imp-coordrole-${row.rowIndex}-${slot}`} value={draft.role} onChange={e => updateCoordDraft(row, slot, { role: e.target.value })}
                                className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full bg-white">
                                <option value="">בחר תפקיד...</option>
                                {coordinatorRoleOptions(row).map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                              </select>
                            </div>
                            <div>
                              <label htmlFor={`imp-coordname-${row.rowIndex}-${slot}`} className="text-[11px] text-slate-500 block mb-0.5">שם מלא</label>
                              <input id={`imp-coordname-${row.rowIndex}-${slot}`} value={draft.name} onChange={e => updateCoordDraft(row, slot, { name: e.target.value })}
                                className="text-xs border border-slate-300 rounded-lg px-2 py-1.5 w-full" />
                            </div>
                          </div>
                        </div>
                      );
                    })}

                    {needFinance && (
                      <div className={`rounded-lg border p-2.5 space-y-1.5 ${r.financeSoftware === undefined ? "bg-white border-amber-100" : "bg-emerald-50 border-emerald-200"}`}>
                        <p className="text-xs text-slate-700">
                          <b>תוכנת כספים לא זוהתה</b>
                          {row.financeSoftwareRaw ? <span className="text-slate-400"> — בקובץ: "{row.financeSoftwareRaw}"</span> : null}
                        </p>
                        <label htmlFor={`imp-finance-${row.rowIndex}`} className="sr-only">בחר תוכנת כספים</label>
                        <select id={`imp-finance-${row.rowIndex}`} value={financeSelectValue}
                          onChange={e => { if (e.target.value) patchRes(row, { financeSoftware: e.target.value === EMPTY ? "" : e.target.value }); }}
                          className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                          <option value="">בחר תוכנה...</option>
                          {FINANCE_SOFTWARE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          <option value={EMPTY}>ללא תוכנת כספים (השאר ריק)</option>
                        </select>
                      </div>
                    )}

                    {(row.fieldIssues || []).map(fi => {
                      if (fi.kind === "tokens") {
                        const done = tokenResolution(row, fi) !== undefined;
                        return (
                          <div key={fi.field} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                            <p className="text-xs text-slate-700">
                              <b>{fi.label} — לא זוהה</b>
                              <span className="text-slate-400"> — בקובץ: "{fi.raw}"</span>
                            </p>
                            {(fi.unknown || []).map((tok, ti) => {
                              const key = tokenKey(fi, tok);
                              const answer = (r.tokens || {})[key];
                              const selId = `imp-tok-${row.rowIndex}-${fi.field}-${ti}`;
                              return (
                                <div key={key} className="flex items-center gap-2 flex-wrap">
                                  <label htmlFor={selId} className="text-xs text-slate-600">"{tok}" =</label>
                                  <select id={selId} value={answer === undefined ? "" : answer === "" ? EMPTY : answer}
                                    onChange={e => { if (e.target.value !== "") setTokenAnswer([{ row }], key, e.target.value === EMPTY ? "" : e.target.value); }}
                                    className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                                    <option value="">בחר...</option>
                                    {fi.options.map(o => <option key={o.value} value={o.value}>{o.value === "other" ? `אחר (הפירוט יהיה "${tok}")` : o.label}</option>)}
                                    <option value={EMPTY}>התעלם מהערך</option>
                                  </select>
                                </div>
                              );
                            })}
                          </div>
                        );
                      }
                      const done = r.fields[fi.field] !== undefined;
                      const inputId = `imp-fld-${row.rowIndex}-${fi.field}`;
                      const selVal = r.fields[fi.field] === undefined ? "" : r.fields[fi.field] === "" ? EMPTY : r.fields[fi.field];
                      const chipDraft = fi.kind === "chips" ? getDraft(row, fi) : null;
                      return (
                        <div key={fi.field} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                          <p className="text-xs text-slate-700">
                            <b>{fi.label} — {fi.missing ? "חסר בקובץ" : "לא זוהה"}</b>
                            {fi.raw ? <span className="text-slate-400"> — בקובץ: "{fi.raw}"</span> : null}
                          </p>

                          {fi.kind === "select" && (
                            <div className="flex items-center gap-2">
                              <label htmlFor={inputId} className="sr-only">{fi.label}</label>
                              <select id={inputId} value={selVal}
                                onChange={e => { if (e.target.value !== "") setField(row, fi.field, e.target.value === EMPTY ? "" : e.target.value); }}
                                className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                                <option value="">בחר...</option>
                                {fi.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                                {fi.allowEmpty && <option value={EMPTY}>השאר ריק</option>}
                              </select>
                              {done && <button type="button" onClick={() => clearField(row, fi.field)} className="text-xs text-slate-400 hover:text-slate-700 underline">שנה</button>}
                            </div>
                          )}

                          {fi.kind === "number" && (
                            <div className="flex items-center gap-2">
                              <label htmlFor={inputId} className="sr-only">{fi.label}</label>
                              <input id={inputId} type="number" min="0" value={getDraft(row, fi)}
                                onChange={e => setDraft(row, fi.field, e.target.value)}
                                className="w-24 text-xs border border-amber-300 rounded-lg px-2 py-1.5" />
                              <button type="button"
                                onClick={() => setField(row, fi.field, getDraft(row, fi) === "" ? null : Number(getDraft(row, fi)))}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">אישור</button>
                              {done && <span className="text-xs text-emerald-800">נשמר: {r.fields[fi.field] ?? "ריק"}</span>}
                            </div>
                          )}

                          {fi.kind === "year" && (
                            <div className="flex items-center gap-2 flex-wrap">
                              <label htmlFor={inputId} className="sr-only">{fi.label}</label>
                              <input id={inputId} inputMode="numeric" maxLength={4} placeholder="למשל 1985" value={getDraft(row, fi) ?? ""}
                                onChange={e => setDraft(row, fi.field, foundedYearInput(e.target.value))}
                                className="w-24 text-xs border border-amber-300 rounded-lg px-2 py-1.5" />
                              <button type="button" disabled={!isValidFoundedYear(getDraft(row, fi))}
                                onClick={() => setField(row, fi.field, foundedYearForApi(getDraft(row, fi)))}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">אישור</button>
                              {!isValidFoundedYear(getDraft(row, fi)) && <span className="text-xs text-red-600" role="alert">{FOUNDED_YEAR_ERROR}</span>}
                              {done && <span className="text-xs text-emerald-800">נשמר: {r.fields[fi.field] ?? "ריק"}</span>}
                            </div>
                          )}

                          {fi.kind === "duration" && (
                            <div className="flex items-center gap-2 flex-wrap">
                              <HourMinuteInput idPrefix={inputId} label={fi.label}
                                minutes={getDraft(row, fi)} onChange={v => setDraft(row, fi.field, v)} />
                              <button type="button" onClick={() => setField(row, fi.field, getDraft(row, fi) ?? null)}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">אישור</button>
                              {done && <span className="text-xs text-emerald-800">נשמר</span>}
                            </div>
                          )}

                          {fi.kind === "chips" && (
                            <div className="space-y-1.5">
                              <div className="flex flex-wrap gap-1">
                                {fi.options.map(o => {
                                  const on = chipDraft.includes(o.value);
                                  return (
                                    <button key={o.value} type="button"
                                      onClick={() => setDraft(row, fi.field, on ? chipDraft.filter(x => x !== o.value) : [...chipDraft, o.value])}
                                      className={`text-xs px-2 py-1 rounded-lg border ${on ? "bg-blue-600 text-white border-blue-600" : "bg-white text-slate-600 border-slate-300"}`}>
                                      {o.label}
                                    </button>
                                  );
                                })}
                              </div>
                              <button type="button" onClick={() => setField(row, fi.field, [...chipDraft])}
                                className="text-xs px-2.5 py-1.5 rounded-lg font-medium bg-amber-600 text-white hover:bg-amber-700">אישור</button>
                              {done && <span className="text-xs text-emerald-800 mr-2">נשמר: {(r.fields[fi.field] || []).join(", ") || "ריק"}</span>}
                            </div>
                          )}
                        </div>
                      );
                    })}

                    {advisorProblemList(row).map(p => {
                      const picked = r.picks[p._key];
                      const done = isPickDone(picked);
                      const candidates = p.kind === "advisor_ambiguous" && p.candidateIds?.length
                        ? allUsers.filter(u => p.candidateIds.includes(u.id))
                        : p.type === "access" ? [...ACCESS_WORD_PICKS, ...allUsers] : allUsers;
                      return (
                        <div key={p._key} className={`rounded-lg border p-2.5 space-y-1.5 ${done ? "bg-emerald-50 border-emerald-200" : "bg-white border-amber-100"}`}>
                          <p className="text-xs text-slate-700">
                            <b>{p.type === "access" ? "גישה" : `יועץ מלווה — ${p.typeLabel}`}:</b>{" "}
                            {p.kind === "advisor_ambiguous"
                              ? <>"{p.token}" תואם למספר משתמשים — יש לבחור</>
                              : <>"{p.token}" לא זוהה כמשתמש במערכת</>}
                          </p>
                          <AdvisorMultiPick
                            idPrefix={`imp-adv-${row.rowIndex}-${p._key}`} label={p.type === "access" ? "בחר משתמש עבור גישה" : `בחר יועץ עבור ${p.typeLabel}`}
                            value={picked} candidates={candidates} allUsers={[...ACCESS_WORD_PICKS, ...allUsers]} forAccess={p.type === "access" && p.kind !== "advisor_ambiguous"}
                            firstPlaceholder="בחר משתמש..." skipLabel="דלג על שיוך זה" skippedText="דילוג על שיוך זה"
                            onChange={v => setPick(row, p._key, v)}
                            onToggleInvite={canInviteUsers ? () => setInviteOpenKey(inviteOpenKey === `${row.rowIndex}:${p._key}` ? null : `${row.rowIndex}:${p._key}`) : undefined}
                          />
                          {inviteOpenKey === `${row.rowIndex}:${p._key}` && picked !== SKIP && (
                            <InviteAdvisorForm
                              onInvited={(u) => { setSessionUsers(prev => [...prev, u]); setPick(row, p._key, [...pickedIds(picked), u.id]); setInviteOpenKey(null); }}
                              onCancel={() => setInviteOpenKey(null)}
                            />
                          )}
                        </div>
                      );
                    })}

                    {effRequiredTypes(row).map(t => {
                      const ids = finalIds(row, t);
                      const pending = ids.length === 0 && (getRes(row).pending || []).includes(t);
                      const missing = ids.length === 0 && !pending;
                      return (
                        <div key={`req-${t}`} className={`rounded-lg border p-2.5 space-y-1.5 ${missing ? "bg-white border-amber-100" : pending ? "bg-orange-50/60 border-orange-200" : "bg-emerald-50 border-emerald-200"}`}>
                          <p className="text-xs text-slate-700">
                            <b>יועץ מלווה — {typeLabel(t)} (חובה)</b> — נדרש לפחות יועץ אחד לפי סוג השירות שנבחר.
                          </p>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {ids.map(id => (
                              <span key={id} className="inline-flex items-center gap-1 text-xs bg-slate-100 rounded-lg px-2 py-1">
                                {userLabel(allUsers, id)}
                                {(getRes(row).adds[t] || []).includes(id) && (
                                  <button type="button" aria-label="הסר יועץ" onClick={() => removeAdvisor(row, t, id)} className="text-slate-400 hover:text-red-600">×</button>
                                )}
                              </span>
                            ))}
                            <select aria-label={`הוסף יועץ ${typeLabel(t)}`} value="" onChange={e => { addAdvisor(row, t, e.target.value); e.target.value = ""; }}
                              className="text-xs border border-amber-300 rounded-lg px-2 py-1.5 bg-white">
                              <option value="">הוסף יועץ...</option>
                              {allUsers.map(u => <option key={u.id} value={u.id}>{u.full_name || u.email}</option>)}
                            </select>
                            {ids.length === 0 && (
                              <button type="button" onClick={() => togglePending(row, t)} aria-pressed={pending}
                                className={`text-xs px-2.5 py-1.5 rounded-lg font-medium border ${pending ? "bg-orange-100 border-orange-300 text-orange-800" : "border-orange-200 text-orange-700 hover:bg-orange-50"}`}>
                                {pending ? "✓ טרם הוגדר" : "טרם הוגדר"}
                              </button>
                            )}
                          </div>
                          {pending && (
                            <p className="text-xs text-orange-700">
                              בית הספר יישמר בלי יועץ מלווה {typeLabel(t)}. עד שיוגדר יועץ, הוא לא יקבל קישור לקביעת פגישה, והמנהלים יקבלו עליו תזכורת יומית.
                            </p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}

          {submitError && <p role="alert" className="text-red-600 bg-red-50 rounded-lg px-3 py-2">{submitError}</p>}
        </div>

        <div className="flex items-center justify-between gap-2 px-6 py-4 border-t border-slate-100 flex-wrap">
          <div className="flex items-center gap-1">
            {onBack && (
              <button type="button" onClick={onBack} title="חזרה למיפוי העמודות (התשובות שנבחרו כאן לא יישמרו)"
                className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">→ חזרה למיפוי העמודות</button>
            )}
            <button type="button" onClick={onClose} className="text-sm px-4 py-2 rounded-xl font-medium text-slate-500 hover:bg-slate-50">ביטול</button>
          </div>
          <div className="flex flex-col items-end gap-1">
            {!allClear && <span className="text-xs text-slate-500">יש לטפל בכל הבעיות או להסיר את השורות הבעייתיות כדי להמשיך</span>}
            <button type="button" onClick={handleSubmit} disabled={submitting || !allClear || includedCount === 0}
              className="text-sm px-4 py-2 rounded-xl font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40 disabled:cursor-not-allowed">
              {submitting ? "מייבא..." : `ייבא ${includedCount} בתי ספר`}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
