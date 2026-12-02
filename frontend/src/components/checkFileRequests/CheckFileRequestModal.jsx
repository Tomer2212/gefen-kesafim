import { Component, Suspense, lazy, useEffect, useMemo, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import CheckFileRequestsLog from "./CheckFileRequestsLog";

// "בקשת קבצים לבדיקה" — the school card's checks tab. Emails chosen contacts of the school a
// personal link to upload the files for a check, with no meeting involved. Backend:
// routers/check_file_requests_router.py (limits, the email, the public link).

const TemplateBodyEditor = lazy(() => import("../tasks/TemplateBodyEditor"));

const ALL_SCOPE = "all";

const MESSAGE_BADGES = [
  { key: "recipient_name", label: "שם הנמען" },
  { key: "school_name", label: "שם בית הספר" },
  { key: "sender_name", label: "השם שלך" },
  { key: "files_list", label: "רשימת הקבצים", critical: true },
  { key: "upload_link", label: "כפתור העלאת הקבצים", critical: true },
  { key: "expires_date", label: "תאריך סיום הקישור", critical: true },
];

class EditorBoundary extends Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(err) { console.error("TemplateBodyEditor failed:", err); }
  render() {
    if (this.state.failed) {
      return (
        <div role="alert" className="flex items-center justify-between gap-2 text-xs text-red-600 border border-red-200 bg-red-50 rounded-lg px-3 py-2">
          <span>טעינת עורך ההודעה נכשלה — יש לרענן את הדף</span>
          <button type="button" onClick={() => window.location.reload()}
            className="shrink-0 rounded-md bg-red-600 text-white font-semibold px-2 py-1 hover:bg-red-700">
            רענן
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  return fallback;
}

export default function CheckFileRequestModal({ schoolId, schoolName, academicYear, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [options, setOptions] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [selected, setSelected] = useState({}); // {email_lower: scope_key}
  const [excluded, setExcluded] = useState({}); // {scope_key: {label: true}}
  const [body, setBody] = useState({ text: "", html: "" });
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [result, setResult] = useState(null);
  const [showLog, setShowLog] = useState(false);

  function load() {
    setLoadError("");
    axios.get(`/schools/${schoolId}/check-file-requests/options`, { params: { academic_year: academicYear } })
      .then(({ data }) => {
        setOptions(data);
        setSelected(Object.fromEntries((data.default_recipients || []).map(r => [r.email.toLowerCase(), r.scope_key])));
        setBody({ text: data.default_body, html: "" });
      })
      .catch(err => setLoadError(errorText(err, "טעינת החלון נכשלה — נסו שוב")));
  }

  useEffect(load, [schoolId, academicYear]);

  const hasDivisions = (options?.divisions || []).length > 0;
  const defaultEmails = useMemo(
    () => new Set((options?.default_recipients || []).map(r => r.email.toLowerCase())),
    [options],
  );
  const divisionLabel = key => (key === ALL_SCOPE ? "כל החטיבות" : options?.divisions.find(d => d.key === key)?.label || key);

  const chosenEmails = Object.keys(selected);
  const scopesInUse = [...new Set(Object.values(selected))];
  const itemsOf = scope => (options?.checklists?.[scope]?.items || []).filter(label => !excluded[scope]?.[label]);
  const emptyScope = scopesInUse.find(scope => itemsOf(scope).length === 0);
  const remaining = options?.remaining ?? 0;
  const overLimit = chosenEmails.length > remaining;
  const canSend = !sending && chosenEmails.length > 0 && !overLimit && !emptyScope && !!body.html;

  function toggleRecipient(contact) {
    const key = contact.email.toLowerCase();
    setSelected(prev => {
      const next = { ...prev };
      if (key in next) delete next[key];
      else next[key] = ALL_SCOPE;
      return next;
    });
  }

  function toggleItem(scope, label) {
    setExcluded(prev => ({ ...prev, [scope]: { ...(prev[scope] || {}), [label]: !prev[scope]?.[label] } }));
  }

  async function send() {
    setSending(true);
    setSendError("");
    try {
      const recipients = chosenEmails.map(email => ({ email, scope_key: selected[email] }));
      const excluded_items = Object.fromEntries(
        Object.entries(excluded).map(([scope, labels]) => [scope, Object.keys(labels).filter(l => labels[l])]),
      );
      const { data } = await axios.post(`/schools/${schoolId}/check-file-requests`, {
        academic_year: academicYear, recipients, excluded_items, body_html: body.html,
      });
      setResult(data);
    } catch (err) {
      setSendError(errorText(err, "שליחת הבקשה נכשלה — נסו שוב"));
      if (err?.response?.status === 429 && err.response.data?.detail?.remaining != null) {
        setOptions(prev => ({ ...prev, remaining: err.response.data.detail.remaining }));
      }
    } finally {
      setSending(false);
    }
  }

  if (showLog) {
    return (
      <CheckFileRequestsLog schoolId={schoolId} schoolName={schoolName} academicYear={academicYear}
        onClose={() => setShowLog(false)} />
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="check-file-request-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-3xl max-h-[92vh] flex flex-col">
        <div className="flex items-start justify-between gap-3 px-6 pt-5 pb-3 border-b border-slate-200">
          <div>
            <h2 id="check-file-request-title" className="text-lg font-bold text-slate-800">בקשת קבצים לבדיקה</h2>
            <p className="text-sm text-slate-500">{schoolName} · שנת לימודים {academicYear}</p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => setShowLog(true)}
              className="text-sm px-3 py-1.5 rounded-xl font-medium btn-ghost">
              תיעוד בקשות
            </button>
            <button type="button" onClick={onClose} aria-label="סגירה"
              className="w-8 h-8 rounded-full hover:bg-slate-100 text-slate-500 text-lg leading-none">✕</button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-4 flex flex-col gap-5">
          {!options && !loadError && <p role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</p>}
          {loadError && (
            <div role="alert" className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2 flex items-center justify-between gap-2">
              <span>{loadError}</span>
              <button type="button" onClick={load} className="underline font-semibold">נסו שוב</button>
            </div>
          )}

          {result && (
            <div role="status" className="text-sm bg-green-50 border border-green-200 text-green-900 rounded-xl px-4 py-3 flex flex-col gap-1">
              <p className="font-semibold">
                {result.failed === 0
                  ? `הבקשה נשלחה ל-${result.sent} ${result.sent === 1 ? "נמען" : "נמענים"}.`
                  : `נשלחה ל-${result.sent}, ונכשלה ל-${result.failed}. שליחה שנכשלה לא נספרת במכסה.`}
              </p>
              <p>כשבית הספר יעלה קבצים תקבלו התראה, ומשם תוכלו להריץ את הבדיקה. נותרו החודש {result.remaining} מתוך {options?.monthly_limit}.</p>
              <div className="flex gap-2 mt-1">
                <button type="button" onClick={() => setShowLog(true)} className="underline font-semibold">לתיעוד הבקשות</button>
              </div>
            </div>
          )}

          {options && !result && (
            <>
              <div className="text-sm text-slate-700 bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 leading-relaxed">
                <p>
                  יישלח מייל לאנשי הקשר שתבחרו, עם קישור אישי להעלאת הקבצים לבדיקה.
                  הקישור יהיה פתוח <b>{options.link_days} ימים — עד {options.expires_date}</b>.
                </p>
                <p>כשהקבצים יגיעו, רק אתם תקבלו התראה, ומשם תוכלו להריץ את הבדיקה.</p>
              </div>

              <div className={`text-sm rounded-xl px-4 py-2.5 border ${remaining > 0 ? "bg-blue-50 border-blue-200 text-blue-900" : "bg-red-50 border-red-200 text-red-800"}`}>
                <b>נותרו החודש {remaining} מתוך {options.monthly_limit} בקשות</b> לבית ספר זה.
                {" "}כל נמען נספר כבקשה אחת (גם "בקש שוב את החסרים"). המכסה משותפת לכל המשתמשים בארגון ומתחדשת בתחילת כל חודש.
              </div>

              <fieldset>
                <legend className="text-sm font-semibold text-slate-800 mb-2">למי לשלוח?</legend>
                {options.contacts.length === 0 ? (
                  <p className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                    אין לבית הספר אנשי קשר עם מייל. אפשר להוסיף מייל בלשונית "פרטי בית הספר".
                  </p>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {options.contacts.map(contact => {
                      const key = contact.email.toLowerCase();
                      const checked = key in selected;
                      const id = `cfr-recipient-${key}`;
                      return (
                        <li key={key} className={`flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-3 py-2 ${checked ? "border-blue-300 bg-blue-50/50" : "border-slate-200"}`}>
                          <input id={id} type="checkbox" checked={checked} disabled={contact.opted_out}
                            onChange={() => toggleRecipient(contact)} className="w-4 h-4" />
                          <label htmlFor={id} className={`flex-1 min-w-0 text-sm ${contact.opted_out ? "text-slate-400" : "text-slate-800"}`}>
                            <span className="font-medium">{contact.name}</span>
                            <span className="text-slate-500"> · {contact.role_label}</span>
                            <span className="text-slate-500" dir="ltr"> · {contact.email}</span>
                            {defaultEmails.has(key) && (
                              <span className="mr-2 text-xs bg-amber-100 text-amber-800 rounded-full px-2 py-0.5">אחראי/ת קבצי גפן</span>
                            )}
                            {contact.opted_out && <span className="mr-2 text-xs text-red-700">ביקש/ה הסרה מרשימת התפוצה</span>}
                          </label>
                          {checked && hasDivisions && (
                            <span className="flex items-center gap-1.5 text-sm">
                              <label htmlFor={`${id}-scope`} className="text-slate-600">עבור:</label>
                              <select id={`${id}-scope`} value={selected[key]}
                                onChange={e => setSelected(prev => ({ ...prev, [key]: e.target.value }))}
                                className="border border-slate-300 rounded-lg px-2 py-1 text-sm bg-white">
                                <option value={ALL_SCOPE}>כל החטיבות</option>
                                {options.divisions.map(d => <option key={d.key} value={d.key}>{d.label}</option>)}
                              </select>
                            </span>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </fieldset>

              {scopesInUse.length > 0 && (
                <div className="flex flex-col gap-3">
                  <p className="text-sm font-semibold text-slate-800">אילו קבצים לבקש?</p>
                  {scopesInUse.map(scope => {
                    const list = options.checklists[scope] || { items: [] };
                    return (
                      <fieldset key={scope} className="rounded-lg border border-slate-200 px-3 py-2">
                        {hasDivisions && <legend className="text-sm font-medium text-slate-700 px-1">{divisionLabel(scope)}</legend>}
                        {list.no_baseline_this_year && (
                          <p className="text-xs text-amber-800 mb-1.5">טרם בוצעה בדיקה בשנת לימודים זו, ולכן הרשימה כללית.</p>
                        )}
                        <ul className="flex flex-col gap-1">
                          {list.items.map((label, i) => {
                            const id = `cfr-item-${scope}-${i}`;
                            return (
                              <li key={label} className="flex items-center gap-2">
                                <input id={id} type="checkbox" checked={!excluded[scope]?.[label]}
                                  onChange={() => toggleItem(scope, label)} className="w-4 h-4" />
                                <label htmlFor={id} className="text-sm text-slate-700">{label}</label>
                              </li>
                            );
                          })}
                        </ul>
                        {itemsOf(scope).length === 0 && (
                          <p role="alert" className="text-xs text-red-700 mt-1">יש לבחור לפחות קובץ אחד</p>
                        )}
                      </fieldset>
                    );
                  })}
                </div>
              )}

              <div className="flex flex-col gap-1.5">
                <p className="text-sm font-semibold text-slate-800">נוסח ההודעה</p>
                <p className="text-xs text-slate-500">
                  אפשר לערוך את הנוסח. התגיות עם 🔒 (רשימת הקבצים, כפתור ההעלאה ותאריך סיום הקישור) הן חובה ואי אפשר למחוק אותן.
                  כל נמען יקבל רק את הקבצים של החטיבה שנבחרה עבורו.
                </p>
                <EditorBoundary>
                  <Suspense fallback={<div role="status" aria-label="טוען עורך" className="h-[260px] rounded-[0.6rem] border-[1.5px] border-slate-200 bg-white/80" />}>
                    <TemplateBodyEditor value={body.text} html={body.html} onChange={setBody}
                      badges={MESSAGE_BADGES} ariaLabel="נוסח בקשת הקבצים" height={240} />
                  </Suspense>
                </EditorBoundary>
              </div>
            </>
          )}
        </div>

        {options && !result && (
          <div className="px-6 py-3 border-t border-slate-200 flex flex-col gap-2">
            {overLimit && chosenEmails.length > 0 && (
              <p role="alert" className="text-sm text-red-700">
                נבחרו {chosenEmails.length} נמענים, אבל נותרו החודש רק {remaining} בקשות.
              </p>
            )}
            {sendError && <p role="alert" className="text-sm text-red-700">{sendError}</p>}
            <div className="flex justify-start gap-2">
              <button type="button" onClick={send} disabled={!canSend}
                className="px-5 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold disabled:opacity-50 disabled:cursor-not-allowed">
                {sending ? "שולח..." : `שלח בקשה${chosenEmails.length ? ` (${chosenEmails.length} ${chosenEmails.length === 1 ? "נמען" : "נמענים"})` : ""}`}
              </button>
              <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-sm font-medium btn-ghost">ביטול</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
