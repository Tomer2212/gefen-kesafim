import { useEffect, useState } from "react";
import axios from "axios";
import CapacityStep from "./CapacityStep";
import CapacitySimulator from "./CapacitySimulator";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { MONTH_NAMES } from "./roundsShared";

// "שעות ליועצים" in the round dashboard (a round by the work plan): the last daily
// "היצע מול ביקוש" check of its meetings still not booked (GET /rounds/{id}/capacity —
// backend/round_capacity_daily.py, every Sun–Thu morning) and "לבדוק עכשיו"
// (POST /rounds/{id}/capacity/refresh). onShort(bool): some advisor is short of time (the
// dashboard's red line). A short line holds new requests of that advisor and month until a
// manager presses "לאפשר שליחה בכל זאת" (POST /rounds/{id}/capacity/override).

function OverrideConfirm({ ask, busy, onConfirm, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  return (
    <div className="fixed inset-0 z-[80] bg-black/40 flex items-center justify-center p-4">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="cap-override-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-xl shadow-xl max-w-md w-full p-5 flex flex-col gap-3" dir="rtl">
        <h2 id="cap-override-title" className="font-bold text-slate-900">לאפשר שליחה בכל זאת?</h2>
        <p className="text-sm text-slate-700">
          בתי ספר יקבלו בקשה לקבוע עם {ask.name} ב{MONTH_NAMES[ask.month] || ask.month}, למרות שחסר לו זמן ביומן. ייתכן שחלק מהם לא ימצאו מועד פנוי.
        </p>
        <div className="flex gap-2 justify-end">
          <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg border border-slate-300 text-slate-700 bg-white hover:bg-slate-50">ביטול</button>
          <button type="button" onClick={onConfirm} disabled={busy} className="px-3 py-1.5 rounded-lg bg-red-600 text-white hover:bg-red-700 disabled:opacity-50">
            {busy ? "שומר..." : "כן, לאפשר שליחה"}
          </button>
        </div>
      </div>
    </div>
  );
}

function checkedText(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date();
  const time = d.toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === today.toDateString() ? `היום ב־${time}` : `${d.toLocaleDateString("he-IL")} ${time}`;
}

// readOnly: view-only access to the round ("הרשאות ניהול") — no check / allow / "מה אם".
export default function RoundCapacitySection({ roundId, onShort, onChanged, readOnly = false }) {
  const [data, setData] = useState(undefined); // undefined = loading
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [ask, setAsk] = useState(null); // {key, name, month} waiting for "כן, לאפשר שליחה"
  const [saving, setSaving] = useState(false);
  const [sim, setSim] = useState(null); // {advisorId, name, month} — "מה אם" open

  async function saveOverride(key, allow) {
    setSaving(true);
    setError("");
    try {
      const r = await axios.post(`/rounds/${roundId}/capacity/override`, { key, allow });
      setData(d => ({ ...d, overrides: r.data.overrides }));
      setAsk(null);
    } catch {
      setError("השמירה נכשלה. נסו שוב.");
    } finally {
      setSaving(false);
    }
  }

  function apply(d) {
    setData(d);
    onShort?.(!!(d?.snapshot?.advisors || []).some(a => a.rows.some(r => r.status === "short")));
  }
  useEffect(() => {
    axios.get(`/rounds/${roundId}/capacity`).then(r => apply(r.data)).catch(() => setError("טעינת הבדיקה נכשלה."));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roundId]);

  async function refresh() {
    setBusy(true);
    setError("");
    try {
      apply((await axios.post(`/rounds/${roundId}/capacity/refresh`)).data);
    } catch {
      setError("הבדיקה נכשלה. נסו שוב בעוד רגע.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section id="round-capacity" aria-labelledby="round-capacity-title" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="round-capacity-title" className="font-bold text-slate-800 text-sm">שעות ליועצים</h3>
        <span className="flex items-center gap-3 text-sm">
          {data?.checked_at && <span className="text-slate-600">נבדק {checkedText(data.checked_at)}</span>}
          {!readOnly && <button type="button" onClick={refresh} disabled={busy} className="px-3 py-1.5 rounded-lg border border-blue-600 text-blue-700 bg-white hover:bg-blue-50 disabled:opacity-50">
            {busy ? "בודק..." : "לבדוק עכשיו"}
          </button>}
        </span>
      </div>
      <p className="text-xs text-slate-600">
        כל בוקר (א'–ה') המערכת בודקת שוב ביומנים של היועצים אם יש להם מספיק זמן לפגישות של הסבב שעוד לא נקבעו. כשנוצר חוסר, יוצר הסבב מקבל התראה.
      </p>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {data === undefined && !error && <p role="status" aria-label="טוען" className="text-sm text-slate-500">טוען...</p>}
      {data && !data.snapshot && !busy && <p className="text-sm text-slate-700">עוד לא נבדק. הבדיקה הראשונה תרוץ מחר בבוקר, או עכשיו בלחיצה על "לבדוק עכשיו".</p>}
      {data?.snapshot && (
        <CapacityStep snapshot={data.snapshot} onRetry={refresh} overrides={data.overrides || {}}
          onOverride={readOnly ? undefined : (key, allow, name, month) => (allow ? setAsk({ key, name, month }) : saveOverride(key, false))}
          onSimulate={readOnly ? undefined : (advisorId, name, month) => setSim({ advisorId, name, month })} />
      )}
      {sim && (
        <CapacitySimulator roundId={roundId} advisorId={sim.advisorId} advisorName={sim.name} month={sim.month} onClose={() => setSim(null)}
          onApplied={r => { if (r.snapshot) apply({ snapshot: r.snapshot, checked_at: r.checked_at, plan_mode: "plan", overrides: r.overrides || {} }); onChanged?.(r); }} />
      )}
      {ask && <OverrideConfirm ask={ask} busy={saving} onConfirm={() => saveOverride(ask.key, true)} onClose={() => setAsk(null)} />}
    </section>
  );
}
