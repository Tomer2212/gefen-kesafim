import { useEffect, useState } from "react";
import axios from "axios";

// "תזכורת יומית למילוי שעון נוכחות" (backend attendance_reminders.py) — owner only, in ניהול →
// הגדרות: on/off, the hour, and who gets it. Explicit save, like the other sections.
const HOURS = Array.from({ length: 13 }, (_, i) => i + 7);
const pad = (h) => String(h).padStart(2, "0");
const hourLabel = (h) => `${pad(h)}:00–${pad(h + 1)}:00`;
const ROLE_OPTIONS = [
  { value: "advisor", label: "יועצים" },
  { value: "manager", label: "מנהלים" },
  { value: "owner", label: "בעלים" },
];
const ROLE_LABEL = { advisor: "יועץ", manager: "מנהל", owner: "בעלים" };
const MODES = [
  { value: "all", label: "כל המשתמשים בארגון" },
  { value: "roles", label: "לפי תפקיד" },
  { value: "users", label: "משתמשים מסוימים" },
];

function toDraft(d) {
  return { enabled: !!d.enabled, hour: d.hour, audience: d.audience || { mode: "all", roles: [], user_ids: [] } };
}

export default function AttendanceReminderSettingsSection({ guardRef = null }) {
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState(null);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState({ type: "", text: "" });

  useEffect(() => {
    axios.get("/org-settings/attendance-reminder")
      .then((r) => { setData(r.data); setDraft(toDraft(r.data)); })
      .catch((err) => setMsg({ type: "error", text: err?.response?.data?.detail || "הטעינה נכשלה — נסו לרענן את הדף" }));
  }, []);

  const dirty = !!data && !!draft && JSON.stringify(draft) !== JSON.stringify(toDraft(data));

  async function save() {
    setSaving(true);
    setMsg({ type: "", text: "" });
    try {
      const r = await axios.put("/org-settings/attendance-reminder", draft);
      setData(r.data);
      setDraft(toDraft(r.data));
      setMsg({ type: "ok", text: "נשמר." });
      return true;
    } catch (err) {
      setMsg({ type: "error", text: err?.response?.data?.detail || "השמירה נכשלה — נסו שוב. מה שבחרתם עדיין כאן." });
      return false;
    } finally {
      setSaving(false);
    }
  }
  function discard() { if (data) setDraft(toDraft(data)); setMsg({ type: "", text: "" }); }

  useEffect(() => {
    if (!guardRef) return undefined;
    guardRef.current = { hasUnsaved: () => dirty, save, discard };
    return () => { guardRef.current = null; };
  });
  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (e) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const set = (patch) => { setDraft((d) => ({ ...d, ...patch })); setMsg({ type: "", text: "" }); };
  const setAud = (patch) => set({ audience: { ...draft.audience, ...patch } });
  const toggle = (list, v) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

  return (
    <section aria-labelledby="org-attendance-reminder-title">
      <h2 id="org-attendance-reminder-title" className="text-xl font-bold text-slate-800 mb-1">תזכורת יומית למילוי שעון נוכחות</h2>
      <p className="text-sm text-slate-600 mb-3">
        בכל בוקר של יום עבודה, בשעה שתבחרו, מי שלא מילא ימים קודמים של החודש בשעון הנוכחות יקבל חלונית והתראה עם הימים האלה,
        וימלא אותם שם. היום עצמו לא נכלל. ביום העבודה הראשון של כל חודש נשלחת תזכורת אחרונה על כל ימי החודש שעבר.
        ימי העבודה נקבעים לפי "שעות עבודה לקביעת פגישות" (ברירת מחדל: ראשון–חמישי).
        כל משתמש יכול לכבות את התזכורת לעצמו בלבד, ולהדליק אותה שוב בטאב "שעון נוכחות" או בהתראות ← "התאמה אישית".
      </p>
      <div className="glass-card rounded-2xl p-5 flex flex-col gap-5">
        {!draft ? (
          msg.text
            ? <p role="alert" className="text-sm text-red-600">{msg.text}</p>
            : <div role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</div>
        ) : (
          <>
            <label className="flex items-center gap-3 cursor-pointer w-fit">
              <input type="checkbox" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })}
                className="w-4 h-4 accent-blue-600" />
              <span className="text-sm font-semibold text-slate-800">להפעיל את התזכורת</span>
            </label>

            {draft.enabled && (
              <>
                <fieldset>
                  <legend className="text-sm font-semibold text-slate-700 mb-2">באיזו שעה החלונית תקפוץ?</legend>
                  <div className="flex flex-wrap gap-2">
                    {HOURS.map((h) => (
                      <button key={h} type="button" aria-pressed={draft.hour === h} onClick={() => set({ hour: h })}
                        className={`text-xs px-3 py-1.5 rounded-full border ${draft.hour === h ? "bg-blue-600 text-white border-blue-600" : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"}`}>
                        {hourLabel(h)}
                      </button>
                    ))}
                  </div>
                  <p className="text-xs text-slate-500 mt-1">מי שלא מחובר בשעה הזו יראה את החלונית כשייכנס למערכת באותו היום.</p>
                </fieldset>

                <fieldset>
                  <legend className="text-sm font-semibold text-slate-700 mb-2">מי יקבל את התזכורת?</legend>
                  <div className="flex flex-wrap gap-4">
                    {MODES.map((m) => (
                      <label key={m.value} className="flex items-center gap-2 text-sm cursor-pointer">
                        <input type="radio" name="attendance-reminder-mode" value={m.value}
                          checked={draft.audience.mode === m.value} onChange={() => setAud({ mode: m.value })} />
                        {m.label}
                      </label>
                    ))}
                  </div>

                  {draft.audience.mode === "roles" && (
                    <div className="flex flex-wrap gap-4 mt-3">
                      {ROLE_OPTIONS.map((r) => (
                        <label key={r.value} className="flex items-center gap-2 text-sm cursor-pointer">
                          <input type="checkbox" checked={draft.audience.roles.includes(r.value)}
                            onChange={() => setAud({ roles: toggle(draft.audience.roles, r.value) })} />
                          {r.label}
                        </label>
                      ))}
                    </div>
                  )}

                  {draft.audience.mode === "users" && (
                    <ul className="mt-3 max-h-64 overflow-y-auto border border-slate-200 rounded-xl divide-y divide-slate-100 bg-white">
                      {data.users.map((u) => (
                        <li key={u.id}>
                          <label className="flex items-center gap-2 px-3 py-2 text-sm cursor-pointer hover:bg-slate-50">
                            <input type="checkbox" checked={draft.audience.user_ids.includes(u.id)}
                              onChange={() => setAud({ user_ids: toggle(draft.audience.user_ids, u.id) })} />
                            <span className="text-slate-800">{u.name}</span>
                            <span className="text-xs text-slate-400">{ROLE_LABEL[u.role] || ""}</span>
                          </label>
                        </li>
                      ))}
                    </ul>
                  )}
                </fieldset>
              </>
            )}

            <div className="flex flex-wrap items-center gap-3">
              <button type="button" onClick={save} disabled={saving || !dirty} className="btn-blue px-5 py-2 text-sm disabled:opacity-50">
                {saving ? "שומר..." : "שמור"}
              </button>
              {dirty && <button type="button" onClick={discard} disabled={saving} className="btn-ghost px-4 py-2 text-sm">ביטול</button>}
              {dirty && !msg.text && <span role="status" className="text-sm text-amber-800">⚠ יש שינויים שלא נשמרו</span>}
              {msg.text && <span role={msg.type === "error" ? "alert" : "status"} className={`text-sm ${msg.type === "error" ? "text-red-600" : "text-green-700"}`}>{msg.text}</span>}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
