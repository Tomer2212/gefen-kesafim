import { useEffect, useRef, useState } from "react";
import { useBlocker, useLocation, useNavigate } from "react-router-dom";
import axios from "axios";
import { Building2, Phone, Handshake, UsersRound } from "lucide-react";
import Sidebar from "../components/Sidebar";
import DirectorySymbolHint from "../components/DirectorySymbolHint";
import { MultiSelectChips } from "../components/MultiSelectChips";
import { AdvisorSearch } from "../components/AdvisorSearch";
import HourMinuteInput from "../components/HourMinuteInput";
import { DEFAULT_ACADEMIC_YEAR } from "../constants/academicYears";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { SLOT_LABELS, slotsForSchool } from "../components/meetings/meetingCoordinatorSlots";
import { GEFEN_FILES_SLOT_LABELS, gefenFilesSlotsForSchool, resolveGefenFilesResponsibleForSlot } from "../components/meetings/gefenFilesResponsibleSlots";
import { QuestionTooltip } from "../components/QuestionTooltip";
import { MINISTRY_STAGE_OPTIONS, MINISTRY_STAGE_OTHER, stageSuggestionForMinistryStage } from "../constants/ministryStages";
import { accountsDraftFromStage, accountsPayload, deriveStage, validateCoversList } from "../constants/gefenAccounts";
import { GefenAccountsEditor } from "../components/GefenAccountsEditor";
import { DISTRICT_OPTIONS } from "../constants/clientEntities";
import MeetingPlanModal from "../components/meetingPlan/MeetingPlanModal";
import GefenCurrentCoordinatorsPrompt, { shouldAskSeparateMeetings } from "../components/meetingPlan/GefenCurrentCoordinatorsPrompt";
import { PLAN_TYPES, SEPARATE_KEY, planTypeSummary, planTypesForCard } from "../constants/meetingPlan";
import SchoolProfileFieldTiles from "../components/SchoolProfileFieldTiles";
import { PROFILE_FIELD_KEYS, foundedYearForApi, isValidFoundedYear } from "../constants/schoolProfileFields";
import { GRADE_LEVEL_OPTIONS } from "../constants/gradeLevels";
import { DuplicateContactPhonesModal } from "../components/DuplicateContactPhonesModal";
import { duplicatePhonesToConfirm, duplicatePhonesKey } from "../components/contactPhoneDuplicates";

// Tags school-data writes for the school card's "תיעוד פעולות" log (backend school_activity.py).
const SURFACE_HEADERS = { headers: { "X-Client-Surface": "add_school" } };

// ── Shared visual language with SchoolPage.jsx's "פרטי בית הספר" tab ──
const SECTION_TITLE_CLS = "text-[23px] font-bold text-black flex items-center gap-2";
function sectionIcon(Icon, accentCls) {
  return (
    <span aria-hidden="true" className={`inline-flex items-center justify-center p-2 rounded-xl flex-shrink-0 ${accentCls}`}>
      <Icon className="w-4 h-4" strokeWidth={2} />
    </span>
  );
}
function sectionTitle(Icon, text, accentCls) {
  return <p className={SECTION_TITLE_CLS}>{text}{sectionIcon(Icon, accentCls)}</p>;
}
const SECTION_HEADER_CLS = "flex items-center justify-between pb-3 mb-4 border-b border-slate-200/60";
const TILE_CLS = "bg-slate-100/70 border border-slate-200/90 rounded-xl py-3.5 px-3 min-h-[76px]";
const TILE_LABEL_CLS = "text-[13px] font-medium text-gray-500 mb-1 block";
const OUTLINE_BTN_CLS = "border border-slate-300 hover:border-slate-400 text-slate-700 bg-white text-xs font-semibold px-3.5 py-2 rounded-lg transition-all";

// ---- constants (mirrored from AdminPage) ----

const FINANCE_SOFTWARE_OPTIONS = [
  { value: "",           label: "בחר" },
  { value: "kesafim2000", label: "כספים 2000" },
  { value: "payscool",   label: "פייסקול" },
  { value: "schoolcash", label: "סקולקאש" },
  { value: "other",      label: "אחר" },
];

const PRINCIPAL_TICHON_ROW  = { label: "מנהל/ת חט\"ע", nameField: "principal_name",         phoneField: "principal_phone",         emailField: "principal_email",         dayOffField: "principal_day_off",         coordValue: "principal", slotRoleKey: "principal" };
const PRINCIPAL_SINGLE_ROW  = { label: "מנהל/ת",       nameField: "principal_name",         phoneField: "principal_phone",         emailField: "principal_email",         dayOffField: "principal_day_off",         coordValue: "principal", slotRoleKey: "principal" };
const PRINCIPAL_CHATIVA_ROW = { label: "מנהל/ת חט\"ב", nameField: "principal_chativa_name", phoneField: "principal_chativa_phone", emailField: "principal_chativa_email", dayOffField: "principal_chativa_day_off", coordValue: "principal_chativa", slotRoleKey: "principal_chativa" };

const SECRETARY_ROW          = { label: "מנהלנ/ית",       nameField: "secretary_name",       phoneField: "secretary_phone",       emailField: "secretary_email",       dayOffField: "secretary_day_off",       coordValue: "secretary", slotRoleKey: "secretary" };
const SECRETARY_CHATIVA_ROW  = { label: "מנהלנ/ית חט\"ב", nameField: "secretary_chativa_name", phoneField: "secretary_chativa_phone", emailField: "secretary_chativa_email", dayOffField: "secretary_chativa_day_off", coordValue: "secretary_chativa", slotRoleKey: "secretary_chativa" };
const FINANCE_ROW            = { label: "אחראי/ת כספים",       nameField: "finance_contact_name",       phoneField: "finance_contact_phone",       emailField: "finance_contact_email",       dayOffField: "finance_contact_day_off",       coordValue: "finance_contact", slotRoleKey: "finance_contact" };
const FINANCE_CHATIVA_ROW    = { label: "אחראי/ת כספים חט\"ב", nameField: "finance_contact_chativa_name", phoneField: "finance_contact_chativa_phone", emailField: "finance_contact_chativa_email", dayOffField: "finance_contact_chativa_day_off", coordValue: "finance_contact_chativa", slotRoleKey: "finance_contact_chativa" };

const CONTACT_ROWS = [SECRETARY_ROW, FINANCE_ROW];

const WEEKDAY_OPTIONS = [
  { value: "sun", label: "א" },
  { value: "mon", label: "ב" },
  { value: "tue", label: "ג" },
  { value: "wed", label: "ד" },
  { value: "thu", label: "ה" },
  { value: "fri", label: "ו" },
];

const STUDY_DAY_OPTIONS = [
  ...WEEKDAY_OPTIONS,
  { value: "sat", label: "ש" },
];

const SECTOR_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "יהודי", label: "יהודי" },
  { value: "ערבי", label: "ערבי" },
  { value: "צ'רקסי", label: "צ'רקסי" },
  { value: "בדואי", label: "בדואי" },
  { value: "דרוזי", label: "דרוזי" },
];

const SUPERVISION_OPTIONS = [
  { value: "", label: "בחר" },
  { value: "ממלכתי", label: "ממלכתי" },
  { value: "ממלכתי דתי", label: "ממלכתי דתי" },
  { value: "חרדי", label: "חרדי" },
];


const ROLE_LABELS    = { owner: "בעלים", manager: "מנהל", advisor: "יועץ" };
const ROLE_SORT_ORDER = { owner: 0, manager: 1, advisor: 2 };
function sortByRole(arr) { return [...arr].sort((a, b) => (ROLE_SORT_ORDER[a.role] ?? 3) - (ROLE_SORT_ORDER[b.role] ?? 3)); }


// "ליווי" section fields — mirrored from SchoolPage.jsx (same project convention: no shared
// constants source for these label maps, duplicated per page like everything else here).
const SERVICE_TYPE_OPTIONS = [
  { value: "gefen", label: "גפן" },
  { value: "current", label: "שוטף" },
  { value: "gefen_current", label: "גפן+שוטף" },
  { value: "district", label: "מחוז" },
  { value: "takuma", label: "תקומה" },
];

const FUNDING_METHOD_OPTIONS = [
  { value: "private", label: "פרטי" },
  { value: "authority", label: "רשות" },
  { value: "district", label: "מחוז" },
  { value: "other", label: "אחר" },
];

const TYPED_SERVICE_TYPES = [
  { key: "gefen", label: "גפן" },
  { key: "current", label: "שוטף" },
  { key: "district", label: "מחוז" },
];

// Which of the 3 typed advisor lists are mandatory, given the school's own "סוג שירות" value —
// gefen_current requires both גפן and שוטף advisors to be set.
function activeServiceTypes(serviceType) {
  if (serviceType === "gefen") return ["gefen"];
  if (serviceType === "current") return ["current"];
  if (serviceType === "district") return ["district"];
  if (serviceType === "gefen_current") return ["gefen", "current"];
  if (serviceType === "takuma") return ["gefen"];
  return [];
}

const CLIENT_STATUS_OPTIONS = [
  { value: "active", label: "פעיל" },
  { value: "inactive", label: "לא פעיל" },
  { value: "in_progress", label: "בתהליך" },
  { value: "former", label: "לקוח עבר" },
];

// Thousands-separated (no decimal) display for "מחיר כולל מע\"מ" — "" for empty.
function formatAmount(v) {
  return v === null || v === undefined || v === "" ? "" : Math.round(Number(v)).toLocaleString("he-IL");
}

// Strips thousands separators back to a plain number (or null if empty) for saving.
function parseAmount(raw) {
  const stripped = String(raw).replace(/,/g, "").trim();
  return stripped === "" ? null : Number(stripped);
}

const EMPTY_FORM = {
  name: "", symbol: "", city: "", authority: "", stage: "", ministry_stage: "", ministry_stage_other_text: "",
  finance_software: "", finance_software_other_text: "", principal_name: "", principal_phone: "",
  principal_email: "", secretary_name: "", secretary_phone: "",
  secretary_email: "", finance_contact_name: "", finance_contact_phone: "",
  finance_contact_email: "", school_phone: "", address: "", district: "",
  restrict_access_to: null, extra_contacts: [],
  principal_day_off: [], secretary_day_off: [], finance_contact_day_off: [],
  meeting_coordinator: null,
  meeting_coordinators: {},
  gefen_files_responsible: {},
  principal_chativa_name: "", principal_chativa_phone: "", principal_chativa_email: "",
  principal_chativa_day_off: [], principal_same_person: true,
  secretary_chativa_name: "", secretary_chativa_phone: "", secretary_chativa_email: "",
  secretary_chativa_day_off: [], secretary_same_person: true,
  finance_contact_chativa_name: "", finance_contact_chativa_phone: "", finance_contact_chativa_email: "",
  finance_contact_chativa_day_off: [], finance_same_person: true,
  education_authority: "", sector: "", supervision: "",
  grade_levels: [], study_days: [], student_count: "",
  ...Object.fromEntries(PROFILE_FIELD_KEYS.map(k => [k, ""])),
};

function validateSymbol(val) {
  if (!val) return "סמל מוסד הוא שדה חובה";
  if (val.length < 5 || val.length > 6) return "נדרש 5 או 6 ספרות";
  return "";
}

function validateSecretaryPhone(phone) {
  if (!phone) return "";
  if (phone.length !== 10 || !phone.startsWith("05")) return "10 ספרות, חייב להתחיל ב-05";
  return "";
}

function validateSchoolPhone(phone) {
  if (!phone) return "";
  // Only the digits count: "02-123-4567" is 021234567
  if (!/^\d{9,10}$/.test(String(phone).replace(/\D/g, ""))) return "9 או 10 ספרות בלבד";
  return "";
}

// ---- AccessSelector (for managers/owners) ----

function AccessSelector({ restrictTo, users, loadingUsers, onChange, schoolAdvisors, onSelectAdvisors }) {
  const [query, setQuery] = useState("");
  const [open, setOpen]   = useState(false);
  const containerRef       = useRef(null);

  const isAll    = restrictTo === null || restrictTo === undefined;
  const selected = restrictTo || [];

  return (
    <div
      ref={containerRef}
      className="relative"
      onBlur={e => { if (!containerRef.current?.contains(e.relatedTarget)) setOpen(false); }}
    >
      <div
        className="input-field flex flex-wrap items-center gap-1.5 min-h-[38px] cursor-pointer"
        role="button" tabIndex={0}
        onClick={() => setOpen(o => !o)}
        onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(o => !o); } }}
        aria-expanded={open} aria-haspopup="listbox"
      >
        {isAll ? (
          <span className="text-xs font-medium px-2.5 py-0.5 rounded-full" style={{ background: "rgba(22,163,74,0.12)", color: "#15803d" }}>כולם</span>
        ) : selected.map(id => {
          const u = users.find(u => u.id === id);
          return u ? (
            <span key={id} className="inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded-full" style={{ background: "rgba(0,112,243,0.08)", color: "#1d4ed8" }}>
              {u.full_name || u.email}
              <button type="button"
                onMouseDown={e => { e.stopPropagation(); e.preventDefault(); const n = selected.filter(i => i !== id); onChange(n.length === 0 ? null : n); }}
                className="hover:text-red-500 leading-none"
                aria-label={`הסר ${u.full_name || u.email} מרשימת הגישה`}>×</button>
            </span>
          ) : null;
        })}
        {selected.length > 0 && (
          <button type="button"
            onMouseDown={e => { e.stopPropagation(); e.preventDefault(); onChange(null); }}
            className="text-xs text-slate-400 hover:text-slate-600 mr-auto px-1"
            aria-label="אפס לכולם">↺ כולם</button>
        )}
      </div>
      {open && (
        <div className="absolute z-30 right-0 left-0 mt-1 border border-slate-200 rounded-xl bg-white shadow-lg">
          <div className="p-2 border-b border-slate-100">
            <label htmlFor="access-sel-search" className="sr-only">חיפוש</label>
            <input id="access-sel-search" type="search" className="input-field text-sm"
              placeholder="חפש יועץ..." value={query} onChange={e => setQuery(e.target.value)} autoComplete="off" />
          </div>
          <div className="max-h-44 overflow-y-auto divide-y divide-slate-50" role="listbox">
            <button type="button" role="option" aria-selected={isAll}
              onMouseDown={e => { e.preventDefault(); onChange(null); setOpen(false); }}
              className="w-full text-right px-4 py-2.5 text-sm hover:bg-green-50 flex items-center gap-2">
              <span className={`w-4 h-4 rounded border flex-shrink-0 ${isAll ? "bg-green-500 border-green-500" : "border-slate-300"}`} aria-hidden="true" />
              <span className="font-medium">כולם</span>
              <span className="text-xs text-slate-400 mr-auto">ללא הגבלה</span>
            </button>
            {schoolAdvisors && schoolAdvisors.length > 0 && (
              <button type="button" role="option"
                onMouseDown={e => {
                  e.preventDefault();
                  if (onSelectAdvisors) { onSelectAdvisors(); } else { const ids = schoolAdvisors.map(a => a.id).filter(Boolean); onChange(ids.length > 0 ? ids : null); }
                  setOpen(false);
                }}
                className="w-full text-right px-4 py-2.5 text-sm hover:bg-blue-50 flex items-center gap-2">
                <span className="w-4 h-4 rounded border border-slate-300 flex-shrink-0" aria-hidden="true" />
                <span className="font-medium">היועצים המלווים שנבחרו</span>
                <span className="text-xs text-slate-400 mr-auto">{schoolAdvisors.length} יועצים</span>
              </button>
            )}
            {sortByRole(loadingUsers ? [] : users)
              .filter(u => !query.trim() || (u.full_name || u.email || "").toLowerCase().includes(query.toLowerCase()))
              .map(u => (
                <button key={u.id} type="button" role="option" aria-selected={selected.includes(u.id)}
                  onMouseDown={e => {
                    e.preventDefault();
                    const newSel = selected.includes(u.id) ? selected.filter(i => i !== u.id) : [...selected, u.id];
                    onChange(newSel.length === 0 ? null : newSel);
                  }}
                  className="w-full text-right px-4 py-2.5 text-sm hover:bg-blue-50 flex items-center gap-2">
                  <span className={`w-4 h-4 rounded border flex-shrink-0 ${selected.includes(u.id) ? "bg-blue-500 border-blue-500" : "border-slate-300"}`} aria-hidden="true" />
                  {u.full_name || u.email}
                  <span className="text-xs text-slate-400 mr-auto">{ROLE_LABELS[u.role]}</span>
                </button>
              ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ---- Navigation blocker modal ----

function NavigationBlockerModal({ onStay, onLeave }) {
  const { ref, handleKeyDown } = useFocusTrap(onStay);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="nav-block-title"
        onKeyDown={handleKeyDown} dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-sm flex flex-col gap-5">
        <div>
          <h2 id="nav-block-title" className="font-bold text-slate-900 text-lg">עזיבת הדף</h2>
          <p className="text-sm text-slate-500 mt-1 leading-relaxed">
            מעבר לעמוד אחר מבלי לסיים את הוספת בית הספר יגרום לאיבוד הנתונים שהוזנו.
            <br />מה ברצונך לעשות?
          </p>
        </div>
        <div className="flex flex-row gap-2">
          <button onClick={onStay}
            className="flex-1 text-sm px-5 py-2.5 rounded-xl font-semibold text-white transition-colors"
            style={{ background: "#16a34a" }}>
            המשך לערוך
          </button>
          <button onClick={onLeave}
            className="flex-1 text-sm px-5 py-2.5 rounded-xl font-semibold text-white transition-colors"
            style={{ background: "#dc2626" }}>
            עבור לעמוד המבוקש
          </button>
        </div>
      </div>
    </div>
  );
}

// ---- Main page component ----

export default function AddSchoolPage() {
  const navigate = useNavigate();
  const location = useLocation();
  // Opened from ניהול → בתי ספר's add-school window: "חזרה" / "ביטול" go back there and reopen it.
  const backTo = location.state?.backTo || null;
  const goBack = () => (backTo ? navigate(backTo, { state: { openAddSchoolMethod: true } }) : navigate("/"));

  // Auth / permission
  const [checking, setChecking]         = useState(true);
  const [myRole, setMyRole]             = useState("");
  const [canSeeAllUsers, setCanSeeAll]  = useState(false);
  // An advisor who edits school cards directly may set every "פרטי ליווי" field while adding too
  // (decided 2026-12-28) — like the card's "ערוך פרטים".
  const [canEditDirectly, setCanEditDirectly] = useState(false);
  const editsAllLivui = canSeeAllUsers || canEditDirectly;
  // "פגישה אחת או נפרדות?" — asked once per coordinator choice (separateAskedForRef) on save.
  const [separatePrompt, setSeparatePrompt] = useState(false);
  const separateAskedForRef = useRef(null);
  // One phone number on several contacts — asked once per set of repeats ("שמור בכל זאת").
  const [phoneDupPrompt, setPhoneDupPrompt] = useState(null);
  const phoneDupConfirmedRef = useRef(null);

  // Form
  const [schoolForm, setSchoolForm]           = useState(EMPTY_FORM);
  // "חשבונות במערכת גפן" — saved with PUT /schools/{id}/accounts right after creation; the
  // stage it implies drives the six-year contact rows live.
  const [accountsDraft, setAccountsDraft] = useState([]);
  // Accounts are per academic year; a new school's list is saved for the current year (like
  // its "פרטי ליווי" fields).
  const schoolStage = deriveStage(accountsDraft);
  const [typedAdvisorIds, setTypedAdvisorIds] = useState({ gefen: [], current: [], district: [] });
  // יועץ מלווה "טרם הוגדר" per type (schools.advisor_pending_types) — kept only while a type has no advisor.
  const [pendingAdvisorTypes, setPendingAdvisorTypes] = useState([]);
  const [yearAdminForm, setYearAdminForm] = useState({
    client_status: null, service_type: null, order_method: [], order_method_other_text: null, order_amount_gefen: null,
    meeting_allocation_gefen: null, meeting_allocation_current: null, meeting_allocation_district: null,
    meeting_duration_gefen: null, meeting_duration_current: null, meeting_duration_district: null,
    meeting_plan: null,
  });
  // "תוכנית עבודה" editor open for this service type, or null.
  const [planType, setPlanType] = useState(null);
  const [accessLinkedToAdvisors, setAccessLinked]   = useState(false);
  const [triedSave, setTriedSave]   = useState(false);
  const [savingSchool, setSaving]   = useState(false);
  const [saveError, setSaveError]   = useState("");
  const [schoolConflict, setSchoolConflict] = useState(null); // {existing_school_id, existing_school_name, existing_school_status} from a 409

  // Data
  const [users, setUsers]                   = useState([]);
  const [loadingUsers, setLoadingUsers]     = useState(false);
  const [existingSymbols, setExistingSymbols] = useState([]);

  // Union of the 3 typed advisor lists — source for "גישה" when linked to "היועצים המלווים".
  const draftLinkedAdvisorIds = [...new Set([...typedAdvisorIds.gefen, ...typedAdvisorIds.current, ...typedAdvisorIds.district])];

  const symbolError      = validateSymbol(schoolForm.symbol);
  const schoolPhoneError = validateSchoolPhone(schoolForm.school_phone);

  const isDirty = !!(schoolForm.name || schoolForm.symbol || accountsDraft.length > 0 || draftLinkedAdvisorIds.length > 0);
  const blocker = useBlocker(isDirty && !savingSchool);

  // Keep restrict_access_to in sync when "היועצים המלווים" is selected
  useEffect(() => {
    if (!accessLinkedToAdvisors) return;
    setSchoolForm(p => ({ ...p, restrict_access_to: draftLinkedAdvisorIds.length > 0 ? draftLinkedAdvisorIds : null }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typedAdvisorIds, accessLinkedToAdvisors]);

  // On mount: verify permission, load users and existing symbols
  useEffect(() => {
    async function init() {
      try {
        const meRes = await axios.get("/schools/users/me");
        const role  = meRes.data?.role;
        setMyRole(role || "");
        setCanEditDirectly(!!meRes.data?.can_edit_school_directly);

        if (!role) { navigate("/", { replace: true }); return; }

        if (role === "owner") {
          // always allowed
        } else if (typeof meRes.data?.can_add_school === "boolean") {
          // The effective permission (per-user override included).
          if (!meRes.data.can_add_school) { navigate("/", { replace: true }); return; }
        } else if (role === "manager") {
          try {
            const permRes = await axios.get("/schools/permissions/defaults");
            if (permRes.data?.can_add_school?.manager === false) {
              navigate("/", { replace: true }); return;
            }
          } catch {} // permissive fallback on error
        } else if (role === "advisor") {
          try {
            const permRes = await axios.get("/schools/permissions/defaults");
            if (permRes.data?.can_add_school?.advisor === false) {
              navigate("/", { replace: true }); return;
            }
          } catch { navigate("/", { replace: true }); return; }
        } else {
          navigate("/", { replace: true }); return;
        }

        // Managers/owners can see all users for advisor selection. An advisor who may add
        // schools picks the accompanying advisors too (sent with the add as `onboarding`), from
        // the org's name list — /users/all is manager-only.
        if (role !== "advisor") setCanSeeAll(true);
        setLoadingUsers(true);
        try {
          const res = await axios.get(role !== "advisor" ? "/schools/users/all" : "/schools/users/mentionable");
          setUsers(Array.isArray(res.data) ? res.data : []);
        } catch {
          // non-fatal — the advisor pickers offer a retry
        } finally {
          setLoadingUsers(false);
        }

        // Load existing symbols for duplicate check — include_deleted so a symbol belonging
        // to a recycle-bin (pending_deletion) school is caught by this quick client-side
        // check too, not just by the server-side 409 on submit.
        try {
          const sRes = await axios.get("/schools/", { params: { include_deleted: true } });
          setExistingSymbols((sRes.data || []).map(s => s.symbol).filter(Boolean));
        } catch {}

      } catch {
        navigate("/", { replace: true });
      } finally {
        setChecking(false);
      }
    }
    init();
  }, []);

  async function saveSchool(opts = {}) {
    setTriedSave(true);
    setSaveError("");
    setSchoolConflict(null);
    if (!schoolForm.name || validateSymbol(schoolForm.symbol) || !isValidFoundedYear(schoolForm.founded_year)) return;
    if (existingSymbols.includes(schoolForm.symbol)) return;
    const requiredTypes = activeServiceTypes(yearAdminForm.service_type);
    if (yearAdminForm.client_status === "active"
        && requiredTypes.some(t => typedAdvisorIds[t].length === 0 && !pendingAdvisorTypes.includes(t))) {
      setSaveError('יש לבחור לפחות יועץ מלווה אחד עבור כל סוג שירות פעיל (גפן/שוטף/מחוז), או לסמן "טרם הוגדר".');
      return;
    }
    const pendingToSave = pendingAdvisorTypes.filter(t => !typedAdvisorIds[t]?.length);
    if (validateCoversList(accountsDraft.map(d => d.covers))) return;
    if (schoolForm.principal_phone    && validateSecretaryPhone(schoolForm.principal_phone))    return;
    if (schoolForm.secretary_phone    && validateSecretaryPhone(schoolForm.secretary_phone))    return;
    if (schoolForm.finance_contact_phone && validateSecretaryPhone(schoolForm.finance_contact_phone)) return;
    if (schoolStage === "sheshshnati" && !schoolForm.principal_same_person
        && schoolForm.principal_chativa_phone && validateSecretaryPhone(schoolForm.principal_chativa_phone)) return;
    if (schoolStage === "sheshshnati" && !schoolForm.secretary_same_person
        && schoolForm.secretary_chativa_phone && validateSecretaryPhone(schoolForm.secretary_chativa_phone)) return;
    if (schoolStage === "sheshshnati" && !schoolForm.finance_same_person
        && schoolForm.finance_contact_chativa_phone && validateSecretaryPhone(schoolForm.finance_contact_chativa_phone)) return;
    if (schoolForm.school_phone       && validateSchoolPhone(schoolForm.school_phone))          return;
    const requiredSlots = slotsForSchool({ ...schoolForm, stage: schoolStage }, yearAdminForm.service_type);
    if (requiredSlots.some(slot => !schoolForm.meeting_coordinators?.[slot])) return;
    const phoneDupes = duplicatePhonesToConfirm(null, { ...schoolForm, stage: schoolStage });
    if (phoneDupes.length && phoneDupConfirmedRef.current !== duplicatePhonesKey(phoneDupes)) {
      setPhoneDupPrompt(phoneDupes);
      return;
    }
    // Different גפן and שוטף coordinators: one combined meeting or separate ones? (work plan —
    // saved only by those who may edit it, editsAllLivui below)
    let yaForm = yearAdminForm;
    if (opts.markSeparate) {
      yaForm = { ...yearAdminForm, meeting_plan: { ...(yearAdminForm.meeting_plan || {}), [SEPARATE_KEY]: true } };
      setYearAdminForm(yaForm);
    } else if (editsAllLivui && separateAskedForRef.current !== JSON.stringify(schoolForm.meeting_coordinators || {})
        && shouldAskSeparateMeetings({
          before: null, after: { ...schoolForm, stage: schoolStage },
          serviceType: yearAdminForm.service_type, plan: yearAdminForm.meeting_plan,
        })) {
      setSeparatePrompt(true);
      return;
    }

    setSaving(true);
    try {
      // "אותו X לשתי החטיבות" — the חט"ב fields are hidden in the UI, so keep them in sync
      // with the חט"ע ones rather than sending stale/blank data.
      const chativaSync = {
        ...((schoolStage === "sheshshnati" && schoolForm.principal_same_person)
          ? {
              principal_chativa_name: schoolForm.principal_name,
              principal_chativa_phone: schoolForm.principal_phone,
              principal_chativa_email: schoolForm.principal_email,
              principal_chativa_day_off: schoolForm.principal_day_off,
            }
          : {}),
        ...((schoolStage === "sheshshnati" && schoolForm.secretary_same_person)
          ? {
              secretary_chativa_name: schoolForm.secretary_name,
              secretary_chativa_phone: schoolForm.secretary_phone,
              secretary_chativa_email: schoolForm.secretary_email,
              secretary_chativa_day_off: schoolForm.secretary_day_off,
            }
          : {}),
        ...((schoolStage === "sheshshnati" && schoolForm.finance_same_person)
          ? {
              finance_contact_chativa_name: schoolForm.finance_contact_name,
              finance_contact_chativa_phone: schoolForm.finance_contact_phone,
              finance_contact_chativa_email: schoolForm.finance_contact_email,
              finance_contact_chativa_day_off: schoolForm.finance_contact_day_off,
            }
          : {}),
      };
      // Legacy single-value mirror — schools_router.py's create_school still requires the old
      // `meeting_coordinator` field until every surface is off it; any one assigned slot
      // satisfies that check. Safe to drop once retired there.
      const legacyCoordinatorSync = { meeting_coordinator: Object.values(schoolForm.meeting_coordinators || {}).find(Boolean) || null };
      const studentCountValue = schoolForm.student_count === "" || schoolForm.student_count == null
        ? null
        : parseInt(schoolForm.student_count, 10);
      let res;
      try {
        // An advisor's "פרטי ליווי" go with the add itself — the only path where they may set them.
        const onboarding = canSeeAllUsers ? {} : {
          onboarding: {
            client_status: yearAdminForm.client_status || null,
            service_type: yearAdminForm.service_type || null,
            typed_advisors: typedAdvisorIds,
            ...(editsAllLivui ? {
              order_method: yearAdminForm.order_method?.length ? yearAdminForm.order_method : null,
              order_method_other_text: yearAdminForm.order_method_other_text || null,
            } : {}),
            ...Object.fromEntries(TYPED_SERVICE_TYPES.flatMap(({ key }) => [
              [`meeting_allocation_${key}`, yearAdminForm[`meeting_allocation_${key}`] ?? null],
              [`meeting_duration_${key}`, yearAdminForm[`meeting_duration_${key}`] ?? null],
            ])),
          },
        };
        res = await axios.post("/schools/", { ...schoolForm, ...chativaSync, ...legacyCoordinatorSync, stage: null, student_count: studentCountValue, founded_year: foundedYearForApi(schoolForm.founded_year),
          ...(pendingToSave.length ? { advisor_pending_types: pendingToSave } : {}), ...onboarding }, SURFACE_HEADERS);
      } catch (err) {
        const detail = err?.response?.data?.detail;
        if (err?.response?.status === 409 && detail?.code === "duplicate_symbol") {
          setSchoolConflict(detail);
          return false;
        }
        throw err;
      }
      const newId  = res.data.id;
      if (accountsDraft.length > 0) {
        await axios.put(`/schools/${newId}/accounts`, accountsPayload(accountsDraft), { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...SURFACE_HEADERS });
      }

      // Advisors are auto-assigned by the backend for the advisor role; managers/owners assign
      // explicitly, per service type — the typed endpoint also upserts the general access row.
      if (canSeeAllUsers) {
        for (const type of ["gefen", "current", "district"]) {
          for (const advisorId of typedAdvisorIds[type]) {
            await axios.post(`/schools/${newId}/advisors/${type}`, { advisor_id: advisorId }, SURFACE_HEADERS);
          }
        }
        await axios.put(`/schools/${newId}/year-admin-data`, { ...yaForm, academic_year: DEFAULT_ACADEMIC_YEAR }, SURFACE_HEADERS);
      } else {
        // Advisor role: "מחיר כולל מע\"מ" (open to every advisor), and the work plan for one who
        // edits directly — the add above already gave them access to the new school.
        const plan = canEditDirectly && yaForm.meeting_plan && Object.keys(yaForm.meeting_plan).length ? yaForm.meeting_plan : null;
        if (yearAdminForm.order_amount_gefen != null || plan) {
          await axios.put(`/schools/${newId}/year-admin-data`, {
            order_amount_gefen: yearAdminForm.order_amount_gefen,
            ...(plan ? { meeting_plan: plan } : {}),
          }, { params: { academic_year: DEFAULT_ACADEMIC_YEAR }, ...SURFACE_HEADERS });
        }
      }

      navigate(`/school/${newId}`);
    } catch {
      setSaveError("שגיאה בשמירה — נסה שוב");
    } finally {
      setSaving(false);
    }
  }

  if (checking) {
    return (
      <div dir="rtl" className="bg-scene min-h-screen">
        <Sidebar dark />
        <div style={{ marginRight: "var(--sidebar-w, 240px)" }} className="flex justify-center py-24">
          <div role="status" aria-label="טוען" className="spinner w-8 h-8" />
        </div>
      </div>
    );
  }

  return (
    <div dir="rtl" className="bg-scene min-h-screen">
      <Sidebar dark />

      <div style={{ marginRight: "var(--sidebar-w, 240px)", transition: "margin-right 0.25s cubic-bezier(0.4,0,0.2,1)" }}>
        <div className="max-w-[100rem] mx-auto px-6 py-10">

          {/* Header */}
          <div className="mb-8 flex items-center gap-3">
            <button onClick={goBack}
              className="text-slate-400 hover:text-slate-700 transition-colors text-sm"
              aria-label={backTo ? "חזרה לבחירת אופן ההוספה" : "חזרה לרשימת בתי ספר"}>← חזרה</button>
            <h1 className="text-2xl font-bold text-slate-900">הוספת בית ספר חדש</h1>
          </div>

          {/* Form card */}
          <div className="bg-white rounded-2xl border border-slate-200/60 shadow-sm px-6 py-5">
            <div className={SECTION_HEADER_CLS}>
              {sectionTitle(Building2, "פרטי בית הספר", "bg-blue-50 text-blue-600")}
            </div>

            {/* 3×3 tile grid — same visual language as SchoolPage.jsx's פרטי מוסד */}
            <div className="grid grid-cols-3 gap-3">
              <div className={TILE_CLS}>
                <label htmlFor="school-name" className={TILE_LABEL_CLS}>שם מוסד</label>
                <input id="school-name" className={`input-field ${triedSave && !schoolForm.name ? "border-red-400" : ""}`}
                  autoComplete="off" value={schoolForm.name}
                  onChange={e => setSchoolForm(p => ({ ...p, name: e.target.value }))} />
                {triedSave && !schoolForm.name && <span className="text-xs text-red-500 block mt-0.5" role="alert">שדה חובה</span>}
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-city" className={TILE_LABEL_CLS}>עיר</label>
                <input id="school-city" className="input-field" autoComplete="off" value={schoolForm.city}
                  onChange={e => setSchoolForm(p => ({ ...p, city: e.target.value }))} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-finance-software" className={TILE_LABEL_CLS}>תוכנת כספים</label>
                <select id="school-finance-software" className="input-field text-sm"
                  value={schoolForm.finance_software}
                  onChange={e => {
                    const v = e.target.value;
                    setSchoolForm(p => ({ ...p, finance_software: v, ...(v !== "other" && { finance_software_other_text: "" }) }));
                  }}>
                  {FINANCE_SOFTWARE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
                {schoolForm.finance_software === "other" && (
                  <input
                    type="text"
                    aria-label="תוכנת כספים - אחר, פירוט"
                    placeholder="פירוט (לא חובה)"
                    className="input-field text-sm mt-1"
                    autoComplete="off"
                    value={schoolForm.finance_software_other_text}
                    onChange={e => setSchoolForm(p => ({ ...p, finance_software_other_text: e.target.value }))}
                  />
                )}
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-symbol" className={TILE_LABEL_CLS}>סמל מוסד</label>
                <input id="school-symbol"
                  className={`input-field ${triedSave && symbolError ? "border-red-400" : ""}`}
                  autoComplete="off" value={schoolForm.symbol}
                  onChange={e => setSchoolForm(p => ({ ...p, symbol: e.target.value.replace(/\D/g, "").slice(0, 6) }))}
                  dir="ltr" inputMode="numeric" maxLength={6} />
                {schoolForm.symbol.length > 0 && symbolError && <span className="text-xs text-red-500 block mt-0.5" role="alert">{symbolError}</span>}
                {triedSave && !schoolForm.symbol && <span className="text-xs text-red-500 block mt-0.5" role="alert">שדה חובה</span>}
                {triedSave && schoolForm.symbol && !symbolError && existingSymbols.includes(schoolForm.symbol) && (
                  <span className="text-xs text-red-500 block mt-0.5" role="alert">סמל זה כבר קיים בארגון</span>
                )}
                {!schoolConflict && <DirectorySymbolHint symbol={schoolForm.symbol} />}
                {schoolConflict && (
                  <div role="alert" className="text-xs text-red-600 mt-1 flex items-center gap-2 flex-wrap">
                    {/* No id = a school the caller can't see (the server hides its name too). */}
                    {!schoolConflict.existing_school_id ? (
                      <span>בית ספר עם סמל זה כבר קיים במערכת, ואין לך גישה אליו — פנו למנהל.</span>
                    ) : (<>
                    <span>
                      בית ספר עם סמל זה כבר קיים — <b>{schoolConflict.existing_school_name}</b>
                      {schoolConflict.existing_school_status === "pending_deletion" ? " (בסל מחזור)" : schoolConflict.existing_school_status === "directory" ? " (פתחו אותו בעבר ממאגר בתי הספר — בכרטיס שלו אפשר להוסיף אותו לרשימת הלקוחות)" : ""}
                    </span>
                    <button type="button" onClick={() => navigate(`/school/${schoolConflict.existing_school_id}${schoolConflict.existing_school_status === "directory" ? "?onboard=1" : ""}`)}
                      className="underline font-medium hover:text-red-700">
                      מעבר לכרטיס בית הספר
                    </button>
                    </>)}
                  </div>
                )}
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-authority" className={TILE_LABEL_CLS}>בעלות</label>
                <input id="school-authority" className="input-field" autoComplete="off" value={schoolForm.authority}
                  onChange={e => setSchoolForm(p => ({ ...p, authority: e.target.value }))} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-phone" className={TILE_LABEL_CLS}>טלפון בית הספר</label>
                <input id="school-phone"
                  className={`input-field ${schoolForm.school_phone && schoolPhoneError ? "border-red-400" : ""}`}
                  autoComplete="off" value={schoolForm.school_phone}
                  onChange={e => setSchoolForm(p => ({ ...p, school_phone: e.target.value.replace(/\D/g, "").slice(0, 10) }))}
                  dir="ltr" inputMode="numeric" />
                {schoolForm.school_phone && schoolPhoneError && (
                  <span className="text-xs text-red-500 block mt-0.5" role="alert">{schoolPhoneError}</span>
                )}
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-ministry-stage" className={TILE_LABEL_CLS}>שלב חינוך</label>
                <select id="school-ministry-stage" className="input-field text-sm"
                  value={schoolForm.ministry_stage}
                  onChange={e => {
                    const v = e.target.value;
                    setSchoolForm(p => ({ ...p, ministry_stage: v, ...(v !== MINISTRY_STAGE_OTHER && { ministry_stage_other_text: "" }) }));
                    // A one-level Ministry stage says how checks split — pre-fill it only while unset.
                    const suggested = stageSuggestionForMinistryStage(v);
                    if (suggested && accountsDraft.length === 0) setAccountsDraft(accountsDraftFromStage(suggested));
                  }}>
                  <option value="">בחר שלב חינוך</option>
                  {MINISTRY_STAGE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
                {schoolForm.ministry_stage === MINISTRY_STAGE_OTHER && (
                  <input
                    type="text"
                    aria-label="שלב חינוך - אחר, פירוט"
                    placeholder="פירוט (לא חובה)"
                    value={schoolForm.ministry_stage_other_text}
                    onChange={e => setSchoolForm(p => ({ ...p, ministry_stage_other_text: e.target.value }))}
                    className="input-field text-sm mt-1"
                    autoComplete="off"
                  />
                )}
              </div>

              <div className={TILE_CLS}>
                <span className={`${TILE_LABEL_CLS} block`}>חשבונות במערכת גפן</span>
                <GefenAccountsEditor value={accountsDraft} onChange={setAccountsDraft}
                  idPrefix="school-gefen-account" showErrors={triedSave} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-district" className={TILE_LABEL_CLS}>מחוז</label>
                <select id="school-district" className="input-field text-sm"
                  value={schoolForm.district}
                  onChange={e => setSchoolForm(p => ({ ...p, district: e.target.value }))}>
                  <option value="">בחר</option>
                  {DISTRICT_OPTIONS.map(d => <option key={d} value={d}>{d}</option>)}
                </select>
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-address" className={TILE_LABEL_CLS}>כתובת</label>
                <input id="school-address" className="input-field" autoComplete="off" value={schoolForm.address}
                  onChange={e => setSchoolForm(p => ({ ...p, address: e.target.value }))} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-education-authority" className={TILE_LABEL_CLS}>רשות חינוך</label>
                <input id="school-education-authority" className="input-field" autoComplete="off" value={schoolForm.education_authority}
                  onChange={e => setSchoolForm(p => ({ ...p, education_authority: e.target.value }))} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-sector" className={TILE_LABEL_CLS}>מגזר</label>
                <select id="school-sector" className="input-field text-sm"
                  value={schoolForm.sector}
                  onChange={e => setSchoolForm(p => ({ ...p, sector: e.target.value }))}>
                  {SECTOR_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-supervision" className={TILE_LABEL_CLS}>פיקוח</label>
                <select id="school-supervision" className="input-field text-sm"
                  value={schoolForm.supervision}
                  onChange={e => setSchoolForm(p => ({ ...p, supervision: e.target.value }))}>
                  {SUPERVISION_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </div>

              <div className={TILE_CLS}>
                <span className={TILE_LABEL_CLS}>שכבות לימוד</span>
                <MultiSelectChips compact options={GRADE_LEVEL_OPTIONS}
                  selected={schoolForm.grade_levels || []}
                  onChange={v => setSchoolForm(p => ({ ...p, grade_levels: v }))} />
              </div>

              <div className={TILE_CLS}>
                <span className={TILE_LABEL_CLS}>ימי לימוד</span>
                <MultiSelectChips compact options={STUDY_DAY_OPTIONS}
                  selected={schoolForm.study_days || []}
                  onChange={v => setSchoolForm(p => ({ ...p, study_days: v }))} />
              </div>

              <div className={TILE_CLS}>
                <label htmlFor="school-student-count" className={TILE_LABEL_CLS}>מס' תלמידים</label>
                <input id="school-student-count" className="input-field" autoComplete="off" value={schoolForm.student_count}
                  onChange={e => setSchoolForm(p => ({ ...p, student_count: e.target.value.replace(/\D/g, "") }))}
                  inputMode="numeric" />
              </div>

              <SchoolProfileFieldTiles form={schoolForm} setForm={setSchoolForm} idPrefix="school"
                tileCls={TILE_CLS} labelCls={TILE_LABEL_CLS} showErrors={triedSave} />
            </div>

            {/* Contact table */}
            <div className="mt-10 mb-2 pt-6 border-t border-slate-200/60">
              <div className={SECTION_HEADER_CLS}>
                {sectionTitle(Phone, "אנשי קשר", "bg-indigo-50 text-indigo-600")}
              </div>
              {(() => {
                const activeSlots = slotsForSchool({ ...schoolForm, stage: schoolStage }, yearAdminForm.service_type);
                const gefenFilesSlots = gefenFilesSlotsForSchool({ ...schoolForm, stage: schoolStage });
                const contactRows = [
                  schoolStage === "sheshshnati" ? PRINCIPAL_TICHON_ROW : PRINCIPAL_SINGLE_ROW,
                  ...(schoolStage === "sheshshnati" && !schoolForm.principal_same_person ? [PRINCIPAL_CHATIVA_ROW] : []),
                  SECRETARY_ROW,
                  ...(schoolStage === "sheshshnati" && !schoolForm.secretary_same_person ? [SECRETARY_CHATIVA_ROW] : []),
                  FINANCE_ROW,
                  ...(schoolStage === "sheshshnati" && !schoolForm.finance_same_person ? [FINANCE_CHATIVA_ROW] : []),
                ];
                const missingSlots = activeSlots.filter(slot => !schoolForm.meeting_coordinators?.[slot]);
                const gefenRelatedServiceTypes = ["gefen", "gefen_current", "district", "takuma"];
                const missingGefenFilesSlots = gefenRelatedServiceTypes.includes(yearAdminForm.service_type)
                  ? gefenFilesSlots.filter(slot => !resolveGefenFilesResponsibleForSlot(schoolForm, slot))
                  : [];
                const colCount = 5 + activeSlots.length + gefenFilesSlots.length;
                return (
                <>
              <table className="w-full text-sm border border-slate-200 border-collapse font-sans">
                <thead>
                  {activeSlots.length > 1 ? (
                    <>
                      <tr className="bg-slate-100 divide-x divide-slate-200">
                        <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 whitespace-nowrap w-28 align-bottom"></th>
                        <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">שם</th>
                        <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">טלפון</th>
                        <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">מייל</th>
                        <th rowSpan={2} scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 align-bottom">יום חופשי</th>
                        <th colSpan={activeSlots.length} scope="colgroup" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 border-b border-slate-200">מתאם פגישות</th>
                        {gefenFilesSlots.length > 1 ? (
                          <th colSpan={gefenFilesSlots.length} scope="colgroup" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 border-b border-slate-200">
                            <span className="inline-flex items-center justify-center gap-1">
                              אחראי/ת קבצי גפן
                              <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />
                            </span>
                          </th>
                        ) : (
                          <th rowSpan={2} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap align-bottom">
                            <span className="inline-flex items-center justify-center gap-1">
                              אחראי/ת קבצי גפן
                              <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />
                            </span>
                          </th>
                        )}
                      </tr>
                      <tr className="bg-slate-100 divide-x divide-slate-200">
                        {activeSlots.map(slot => (
                          <th key={slot} scope="col" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{SLOT_LABELS[slot]}</th>
                        ))}
                        {gefenFilesSlots.length > 1 && gefenFilesSlots.map(slot => (
                          <th key={slot} scope="col" className="text-center py-2 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{GEFEN_FILES_SLOT_LABELS[slot]}</th>
                        ))}
                      </tr>
                    </>
                  ) : (
                    <tr className="bg-slate-100 divide-x divide-slate-200">
                      <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700 whitespace-nowrap w-28"></th>
                      <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">שם</th>
                      <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">טלפון</th>
                      <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">מייל</th>
                      <th scope="col" className="text-right py-3 px-3 text-xs font-semibold text-gray-700">יום חופשי</th>
                      {activeSlots.map(slot => (
                        <th key={slot} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">{SLOT_LABELS[slot]}</th>
                      ))}
                      {gefenFilesSlots.map((slot, idx) => (
                        <th key={slot} scope="col" className="text-center py-3 px-2 text-xs font-semibold text-gray-700 whitespace-nowrap">
                          <span className="inline-flex items-center justify-center gap-1">
                            {GEFEN_FILES_SLOT_LABELS[slot]}
                            {idx === 0 && <QuestionTooltip text="נא לסמן למי לשלוח בקשה להעלאת קבצים יום לפני פגישת גפן." label="מידע על אחראי/ת קבצי גפן" />}
                          </span>
                        </th>
                      ))}
                    </tr>
                  )}
                </thead>
                <tbody className="divide-y divide-slate-200">
                  {contactRows.map(row => (
                    <tr key={row.nameField + row.slotRoleKey} className="divide-x divide-slate-200">
                      <td className="py-3 pr-1 text-sm font-normal text-gray-900 align-top">{row.label}</td>
                      <td className="py-3 px-2">
                        <label htmlFor={`cname-${row.slotRoleKey}`} className="sr-only">{row.label} שם</label>
                        <input id={`cname-${row.slotRoleKey}`} className="input-field text-sm" autoComplete="off"
                          value={schoolForm[row.nameField]}
                          onChange={e => setSchoolForm(p => ({ ...p, [row.nameField]: e.target.value }))}
                          placeholder="שם..." />
                      </td>
                      <td className="py-3 px-2">
                        <label htmlFor={`cphone-${row.slotRoleKey}`} className="sr-only">{row.label} טלפון</label>
                        <input id={`cphone-${row.slotRoleKey}`}
                          className={`input-field text-sm ${schoolForm[row.phoneField] && validateSecretaryPhone(schoolForm[row.phoneField]) ? "border-red-400" : ""}`}
                          autoComplete="off" value={schoolForm[row.phoneField]}
                          onChange={e => setSchoolForm(p => ({ ...p, [row.phoneField]: e.target.value.replace(/\D/g, "").slice(0, 10) }))}
                          placeholder="טלפון..." dir="ltr" inputMode="numeric" />
                        {schoolForm[row.phoneField] && validateSecretaryPhone(schoolForm[row.phoneField]) && (
                          <span className="text-xs text-red-500 block mt-0.5" role="alert">{validateSecretaryPhone(schoolForm[row.phoneField])}</span>
                        )}
                      </td>
                      <td className="py-3 px-2">
                        <label htmlFor={`cemail-${row.slotRoleKey}`} className="sr-only">{row.label} מייל</label>
                        <input id={`cemail-${row.slotRoleKey}`} className="input-field text-sm" autoComplete="off"
                          value={schoolForm[row.emailField]}
                          onChange={e => setSchoolForm(p => ({ ...p, [row.emailField]: e.target.value }))}
                          placeholder="מייל..." dir="ltr" type="email" />
                      </td>
                      <td className="py-3 px-2">
                        <MultiSelectChips compact options={WEEKDAY_OPTIONS}
                          selected={schoolForm[row.dayOffField] || []}
                          onChange={v => setSchoolForm(p => ({ ...p, [row.dayOffField]: v }))} />
                      </td>
                      {activeSlots.map(slot => (
                        <td key={slot} className="py-3 px-2 text-center">
                          <label htmlFor={`add-coord-${slot}-${row.slotRoleKey}`} className="sr-only">{row.label} — אחראי/ת לתיאום פגישות {SLOT_LABELS[slot]}</label>
                          <input id={`add-coord-${slot}-${row.slotRoleKey}`} type="checkbox"
                            className="w-4 h-4 accent-blue-600"
                            checked={schoolForm.meeting_coordinators?.[slot] === row.slotRoleKey}
                            disabled={!schoolForm[row.nameField]}
                            onChange={e => setSchoolForm(p => ({
                              ...p,
                              meeting_coordinators: { ...p.meeting_coordinators, [slot]: e.target.checked ? row.slotRoleKey : null },
                            }))} />
                        </td>
                      ))}
                      {gefenFilesSlots.map(slot => (
                        <td key={slot} className="py-3 px-2 text-center">
                          <label htmlFor={`add-gefen-files-${slot}-${row.slotRoleKey}`} className="sr-only">{row.label} — אחראי/ת קבצי גפן {GEFEN_FILES_SLOT_LABELS[slot]}</label>
                          <input id={`add-gefen-files-${slot}-${row.slotRoleKey}`} type="checkbox"
                            className="w-4 h-4 accent-sky-600"
                            checked={schoolForm.gefen_files_responsible?.[slot] === row.slotRoleKey}
                            disabled={!schoolForm[row.nameField] || !schoolForm[row.emailField]}
                            onChange={e => setSchoolForm(p => ({
                              ...p,
                              gefen_files_responsible: { ...p.gefen_files_responsible, [slot]: e.target.checked ? row.slotRoleKey : null },
                            }))} />
                        </td>
                      ))}
                    </tr>
                  ))}

                  {schoolStage === "sheshshnati" && (
                    <tr className="divide-x divide-slate-200">
                      <td></td>
                      <td colSpan={4 + activeSlots.length + gefenFilesSlots.length} className="py-3 px-2">
                        <div className="flex flex-col gap-1.5">
                          <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                            <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                              checked={!!schoolForm.principal_same_person}
                              onChange={e => setSchoolForm(p => ({ ...p, principal_same_person: e.target.checked }))} />
                            אותו מנהל/ת לשתי החטיבות
                          </label>
                          <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                            <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                              checked={!!schoolForm.secretary_same_person}
                              onChange={e => setSchoolForm(p => ({ ...p, secretary_same_person: e.target.checked }))} />
                            אות/ה מנהלנ/ית לשתי החטיבות
                          </label>
                          <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                            <input type="checkbox" className="w-3.5 h-3.5 rounded accent-blue-600"
                              checked={!!schoolForm.finance_same_person}
                              onChange={e => setSchoolForm(p => ({ ...p, finance_same_person: e.target.checked }))} />
                            אות/ה אחראי/ת כספים לשתי החטיבות
                          </label>
                        </div>
                      </td>
                    </tr>
                  )}

                  {(schoolForm.extra_contacts || []).map((ec, i) => (
                    <tr key={`extra-${i}`} className="divide-x divide-slate-200">
                      <td className="py-3 pr-1">
                        <label htmlFor={`erole-${i}`} className="sr-only">תפקיד</label>
                        <input id={`erole-${i}`} className="input-field text-sm" value={ec.role}
                          onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], role: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                          autoComplete="off" placeholder="תפקיד..." />
                      </td>
                      <td className="py-3 px-2">
                        <label htmlFor={`ename-${i}`} className="sr-only">שם</label>
                        <input id={`ename-${i}`} className="input-field text-sm" value={ec.name}
                          onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], name: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                          autoComplete="off" placeholder="שם..." />
                      </td>
                      <td className="py-3 px-2">
                        <label htmlFor={`ephone-${i}`} className="sr-only">טלפון</label>
                        <input id={`ephone-${i}`} className="input-field text-sm" value={ec.phone}
                          onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], phone: e.target.value.replace(/\D/g, "").slice(0, 10) }; return { ...p, extra_contacts: ec2 }; })}
                          dir="ltr" inputMode="numeric" autoComplete="off" placeholder="טלפון..." />
                      </td>
                      <td className="py-3 px-2">
                        <div className="flex items-center gap-1">
                          <label htmlFor={`eemail-${i}`} className="sr-only">מייל</label>
                          <input id={`eemail-${i}`} className="input-field text-sm" value={ec.email}
                            onChange={e => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], email: e.target.value }; return { ...p, extra_contacts: ec2 }; })}
                            dir="ltr" type="email" autoComplete="off" placeholder="מייל..." />
                          <button type="button"
                            onClick={() => setSchoolForm(p => {
                              let coord = p.meeting_coordinator;
                              if (coord === `extra:${i}`) coord = null;
                              else if (coord?.startsWith("extra:")) {
                                const j = Number(coord.split(":")[1]);
                                if (j > i) coord = `extra:${j - 1}`;
                              }
                              const remapRef = ref => {
                                if (ref === `extra:${i}`) return null;
                                if (typeof ref === "string" && ref.startsWith("extra:")) {
                                  const j = Number(ref.split(":")[1]);
                                  if (j > i) return `extra:${j - 1}`;
                                }
                                return ref;
                              };
                              const coordinators = Object.fromEntries(
                                Object.entries(p.meeting_coordinators || {}).map(([slot, ref]) => [slot, remapRef(ref)])
                              );
                              const gefenFilesResponsible = Object.fromEntries(
                                Object.entries(p.gefen_files_responsible || {}).map(([slot, ref]) => [slot, remapRef(ref)])
                              );
                              return { ...p, extra_contacts: (p.extra_contacts || []).filter((_, j) => j !== i), meeting_coordinator: coord, meeting_coordinators: coordinators, gefen_files_responsible: gefenFilesResponsible };
                            })}
                            className="text-slate-400 hover:text-red-500 flex-shrink-0 mr-1 text-base leading-none"
                            aria-label="הסר שורת איש קשר">✕</button>
                        </div>
                      </td>
                      <td className="py-3 px-2">
                        <MultiSelectChips compact options={WEEKDAY_OPTIONS}
                          selected={ec.day_off || []}
                          onChange={v => setSchoolForm(p => { const ec2 = [...(p.extra_contacts || [])]; ec2[i] = { ...ec2[i], day_off: v }; return { ...p, extra_contacts: ec2 }; })} />
                      </td>
                      {activeSlots.map(slot => (
                        <td key={slot} className="py-3 px-2 text-center">
                          <label htmlFor={`add-coord-${slot}-extra-${i}`} className="sr-only">איש קשר נוסף {i + 1} — אחראי/ת לתיאום פגישות {SLOT_LABELS[slot]}</label>
                          <input id={`add-coord-${slot}-extra-${i}`} type="checkbox"
                            className="w-4 h-4 accent-blue-600"
                            checked={schoolForm.meeting_coordinators?.[slot] === `extra:${i}`}
                            disabled={!ec.name}
                            onChange={e => setSchoolForm(p => ({
                              ...p,
                              meeting_coordinators: { ...p.meeting_coordinators, [slot]: e.target.checked ? `extra:${i}` : null },
                            }))} />
                        </td>
                      ))}
                      {gefenFilesSlots.map(slot => (
                        <td key={slot} className="py-3 px-2 text-center">
                          <label htmlFor={`add-gefen-files-${slot}-extra-${i}`} className="sr-only">איש קשר נוסף {i + 1} — אחראי/ת קבצי גפן {GEFEN_FILES_SLOT_LABELS[slot]}</label>
                          <input id={`add-gefen-files-${slot}-extra-${i}`} type="checkbox"
                            className="w-4 h-4 accent-sky-600"
                            checked={schoolForm.gefen_files_responsible?.[slot] === `extra:${i}`}
                            disabled={!ec.name || !ec.email}
                            onChange={e => setSchoolForm(p => ({
                              ...p,
                              gefen_files_responsible: { ...p.gefen_files_responsible, [slot]: e.target.checked ? `extra:${i}` : null },
                            }))} />
                        </td>
                      ))}
                    </tr>
                  ))}

                  {(schoolForm.extra_contacts || []).length < 3 && (
                    <tr>
                      <td colSpan={colCount} className="pt-3 pb-1">
                        <button type="button"
                          onClick={() => setSchoolForm(p => ({ ...p, extra_contacts: [...(p.extra_contacts || []), { role: "", name: "", phone: "", email: "" }] }))}
                          className={`${OUTLINE_BTN_CLS} inline-flex items-center gap-1`}>
                          <span aria-hidden="true">+</span> הוסף איש קשר
                        </button>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
              {triedSave && missingSlots.length > 0 && (
                <p className="text-xs text-red-500 mt-1.5" role="alert">יש לבחור אחראי/ת לתיאום פגישות עבור: {missingSlots.map(s => SLOT_LABELS[s]).join(", ")}</p>
              )}
              {missingGefenFilesSlots.length > 0 && (
                <div className="bg-amber-50 border border-amber-200 rounded-xl p-3 text-sm text-amber-800 mt-2">
                  לא הוגדר/ה אחראי/ת קבצי גפן (עם כתובת מייל) עבור: {missingGefenFilesSlots.map(s => GEFEN_FILES_SLOT_LABELS[s]).join(", ")}. פגישות גפן/מחוז/תקומה עתידיות לא ישלחו בקשת קבצים אוטומטית לאיש קשר זה.
                </div>
              )}
                </>
                );
              })()}
            </div>

            {/* ליווי — mirrors SchoolPage.jsx's ליווי section (school_year_admin_data fields) */}
            <div className="mt-10 pt-6 border-t border-slate-200/60">
              <div className={SECTION_HEADER_CLS}>
                {sectionTitle(Handshake, "פרטי ליווי", "bg-emerald-50 text-emerald-600")}
              </div>
              <div className="grid gap-3 grid-cols-3">
                <div className={TILE_CLS}>
                  <label htmlFor="ys-client-status" className={TILE_LABEL_CLS}>סטטוס לקוח</label>
                  <select id="ys-client-status" className="input-field text-sm"
                    value={yearAdminForm.client_status || ""}
                    onChange={e => setYearAdminForm(p => ({ ...p, client_status: e.target.value || null }))}>
                    <option value="">בחר</option>
                    {CLIENT_STATUS_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                </div>

                <div className={TILE_CLS}>
                  <label htmlFor="ys-service-type" className={TILE_LABEL_CLS}>סוג שירות</label>
                  <select id="ys-service-type" className="input-field text-sm"
                    value={yearAdminForm.service_type || ""}
                    onChange={e => setYearAdminForm(p => ({ ...p, service_type: e.target.value || null }))}>
                    <option value="">בחר</option>
                    {SERVICE_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                </div>

                <div className={TILE_CLS}>
                  <label htmlFor="ys-order-amount" className={TILE_LABEL_CLS}>מחיר כולל מע"מ</label>
                  <input id="ys-order-amount" className="input-field text-sm" type="text" inputMode="numeric" autoComplete="off"
                    defaultValue={formatAmount(yearAdminForm.order_amount_gefen)}
                    onBlur={e => {
                      const v = parseAmount(e.target.value);
                      e.target.value = formatAmount(v);
                      setYearAdminForm(p => ({ ...p, order_amount_gefen: v }));
                    }} />
                </div>

                {editsAllLivui && (
                  <div className={TILE_CLS}>
                    <span className={TILE_LABEL_CLS}>אמצעי הזמנה</span>
                    <MultiSelectChips compact options={FUNDING_METHOD_OPTIONS}
                      selected={yearAdminForm.order_method || []}
                      onChange={v => setYearAdminForm(p => ({ ...p, order_method: v.length ? v : [] }))} />
                    {(yearAdminForm.order_method || []).includes("other") && (
                      <input
                        type="text"
                        aria-label="אמצעי הזמנה - אחר, פירוט"
                        placeholder="פירוט (לא חובה)"
                        className="input-field text-sm mt-1"
                        defaultValue={yearAdminForm.order_method_other_text || ""}
                        onBlur={e => {
                          const v = e.target.value.trim();
                          setYearAdminForm(p => ({ ...p, order_method_other_text: v || null }));
                        }} />
                    )}
                  </div>
                )}

                {editsAllLivui && (
                  <div className={`${TILE_CLS} col-span-2`}>
                    <span className={`${TILE_LABEL_CLS} inline-flex items-center gap-1.5`}>
                      גישה
                      <span title="בחר למי תהיה גישה לצפות בנתוני בית הספר."
                        className="w-4 h-4 rounded-full border border-slate-300 text-slate-400 text-xs flex items-center justify-center flex-shrink-0 cursor-help"
                        aria-label="מידע על הגדרת גישה">?</span>
                    </span>
                    <AccessSelector
                      restrictTo={schoolForm.restrict_access_to}
                      users={users}
                      loadingUsers={loadingUsers}
                      onChange={val => { setAccessLinked(false); setSchoolForm(p => ({ ...p, restrict_access_to: val })); }}
                      onSelectAdvisors={() => setAccessLinked(true)}
                      schoolAdvisors={draftLinkedAdvisorIds.map(id => users.find(u => u.id === id)).filter(Boolean)}
                    />
                  </div>
                )}
              </div>

              {!canSeeAllUsers && (
                <p className="text-sm text-slate-500 py-1 mt-2">הגישה לבית הספר תינתן לך אוטומטית. את היועצים המלווים בוחרים למטה — הם יכולים להיות גם משתמשים אחרים.</p>
              )}

              {/* Per-service-type sub-sections: יועץ מלווה / הקצאת פגישות / זמן לפגישה, per
                  גפן/שוטף/מחוז — replaces the old single flat "יועצים אחראיים" field. An advisor
                  sets the advisors, allocation and meeting length too (only while adding — decided
                  2026-12-25; sent in `onboarding`); the work plan stays manager-only. */}
                <div className="mt-6 pt-6 border-t border-slate-200/60">
                  <div className={SECTION_HEADER_CLS}>
                    {sectionTitle(UsersRound, "יועצים מלווים", "bg-violet-50 text-violet-600")}
                  </div>
                  <div className="grid grid-cols-3 gap-4">
                  {TYPED_SERVICE_TYPES.map(({ key, label }) => {
                    const isRequired = activeServiceTypes(yearAdminForm.service_type).includes(key);
                    const isPending = pendingAdvisorTypes.includes(key) && typedAdvisorIds[key].length === 0;
                    const invalid = triedSave && isRequired && typedAdvisorIds[key].length === 0 && !isPending;
                    return (
                      <div key={key} className="bg-slate-50/70 border border-slate-200/70 rounded-xl p-3">
                        <p className="text-sm font-semibold text-slate-700 text-center mb-3">
                          {label}{isRequired && <span className="text-red-500"> *</span>}
                        </p>
                        <div style={{ display: "grid", gridTemplateColumns: "max-content 1fr", columnGap: 10, alignItems: "start" }}>
                          <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">יועץ מלווה:</span>
                          <div className="py-0.5">
                            <AdvisorSearch compact schoolId="new" selectedIds={typedAdvisorIds[key]} users={users} loadingUsers={loadingUsers}
                              onChange={ids => setTypedAdvisorIds(p => ({ ...p, [key]: ids }))}
                              invalid={invalid} pending={isPending}
                              onPendingChange={on => {
                                if (on) setTypedAdvisorIds(p => ({ ...p, [key]: [] }));
                                setPendingAdvisorTypes(p => on ? [...new Set([...p, key])] : p.filter(t => t !== key));
                              }} />
                            {invalid && (
                              <span className="text-xs text-red-500 mt-1 block" role="alert">יש לבחור לפחות יועץ אחד, או לסמן "טרם הוגדר"</span>
                            )}
                          </div>

                          <label htmlFor={`ys-alloc-${key}`} className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">הקצאת פגישות:</label>
                          <div className="py-0.5">
                            <input id={`ys-alloc-${key}`} type="number" min="0" className="input-field text-sm"
                              value={yearAdminForm[`meeting_allocation_${key}`] ?? ""}
                              onChange={e => {
                                const v = e.target.value === "" ? null : Number(e.target.value);
                                setYearAdminForm(p => ({ ...p, [`meeting_allocation_${key}`]: v }));
                              }} />
                          </div>

                          {editsAllLivui && (<>
                          <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">תוכנית עבודה:</span>
                          <div className="py-0.5 flex items-center gap-2 min-w-0">
                            <span className="text-sm text-slate-700 truncate" title={planTypeSummary(yearAdminForm.meeting_plan, key) || undefined}>
                              {planTypeSummary(yearAdminForm.meeting_plan, key) || "—"}
                            </span>
                            <button type="button" onClick={() => setPlanType(key)}
                              className="shrink-0 text-xs px-2.5 py-1 rounded-lg border border-slate-300 hover:bg-white"
                              aria-label={`עריכת תוכנית עבודה ${label}`}>עריכה</button>
                          </div>
                          </>)}

                          <span className="text-sm text-slate-500 whitespace-nowrap flex-shrink-0 pt-[7px]">זמן לפגישה:</span>
                          <div className="py-0.5">
                            <HourMinuteInput idPrefix={`ys-duration-${key}`} label={`זמן לפגישה [${label}]`}
                              minutes={yearAdminForm[`meeting_duration_${key}`] ?? null}
                              onChange={v => setYearAdminForm(p => ({ ...p, [`meeting_duration_${key}`]: v }))} />
                          </div>
                        </div>
                      </div>
                    );
                  })}
                  </div>
                </div>
            </div>

            {phoneDupPrompt && (
              <DuplicateContactPhonesModal
                groups={phoneDupPrompt}
                onCancel={() => setPhoneDupPrompt(null)}
                onConfirm={() => {
                  phoneDupConfirmedRef.current = duplicatePhonesKey(phoneDupPrompt);
                  setPhoneDupPrompt(null);
                  saveSchool();
                }}
              />
            )}

            {separatePrompt && (
              <GefenCurrentCoordinatorsPrompt
                onClose={() => setSeparatePrompt(false)}
                onSeparate={() => {
                  setSeparatePrompt(false);
                  separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                  saveSchool({ markSeparate: true });
                }}
                onCombined={() => {
                  setSeparatePrompt(false);
                  separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                  saveSchool();
                }}
                onOpenPlan={() => {
                  setSeparatePrompt(false);
                  separateAskedForRef.current = JSON.stringify(schoolForm.meeting_coordinators || {});
                  setPlanType("gefen");
                }}
              />
            )}

            {planType && (
              <MeetingPlanModal
                types={planTypesForCard(yearAdminForm.service_type,
                  PLAN_TYPES.filter(t => typedAdvisorIds[t]?.length), planType)}
                plan={yearAdminForm.meeting_plan}
                school={schoolForm}
                allocations={Object.fromEntries(PLAN_TYPES.map(t => [t, yearAdminForm[`meeting_allocation_${t}`]]))}
                saveLabel="אישור"
                academicYear={DEFAULT_ACADEMIC_YEAR}
                onSave={plan => { setYearAdminForm(p => ({ ...p, meeting_plan: plan })); setPlanType(null); }}
                onClose={() => setPlanType(null)}
              />
            )}

            {/* Actions */}
            <div className="flex items-center gap-3 mt-5">
              <button onClick={() => saveSchool()} disabled={savingSchool} className="btn-blue text-sm px-5 py-2">
                {savingSchool ? "שומר..." : "שמור"}
              </button>
              <button onClick={goBack} className="btn-ghost text-sm px-5 py-2">ביטול</button>
              {saveError && <span role="alert" className="text-sm text-red-500">{saveError}</span>}
            </div>
          </div>

        </div>
      </div>

      {blocker.state === "blocked" && (
        <NavigationBlockerModal
          onStay={() => blocker.reset?.()}
          onLeave={() => blocker.proceed?.()}
        />
      )}
    </div>
  );
}
