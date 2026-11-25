import { useEffect, useState } from "react";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";

// Schools that left a round because their details changed (backend/round_membership.py). They're
// out by default; the manager may put one back exactly as it was, or confirm.

export function membershipReasons(reasons) {
  return (reasons || []).map(r => (r.value ? `${r.label}: ${r.value}` : r.label)).join(", ");
}

// items: [{school_id, name, symbol, reasons}]. onDecided(schoolIds) after each saved answer.
export function RoundMembershipList({ roundId, items, onDecided }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function decide(ids, keep) {
    setBusy(true);
    setError("");
    try {
      await axios.post(`/rounds/${roundId}/membership-decision`, { school_ids: ids, keep });
      onDecided?.(ids);
    } catch {
      setError("השמירה נכשלה — נסו שוב.");
    } finally {
      setBusy(false);
    }
  }

  const all = items.map(i => i.school_id);
  return (
    <div className="flex flex-col gap-2 text-sm">
      <ul className="divide-y divide-slate-100 border border-slate-200 rounded-xl max-h-[45vh] overflow-y-auto">
        {items.map(i => (
          <li key={i.school_id} className="px-3 py-2 flex flex-wrap items-center justify-between gap-2">
            <span>
              <span className="font-medium text-slate-800">{i.name}{i.symbol && !(i.name || "").includes(i.symbol) ? ` (${i.symbol})` : ""}</span>
              <span className="block text-xs text-slate-600">מה השתנה — {membershipReasons(i.reasons)}</span>
            </span>
            <span className="flex gap-1.5">
              <button type="button" disabled={busy} onClick={() => decide([i.school_id], true)} aria-label={`החזר לסבב את ${i.name}`}
                className="text-xs px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-100 disabled:opacity-50">החזר לסבב כפי שהיה</button>
              <button type="button" disabled={busy} onClick={() => decide([i.school_id], false)} aria-label={`אשר את הוצאת ${i.name} מהסבב`}
                className="text-xs px-2.5 py-1.5 rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">אשר הוצאה</button>
            </span>
          </li>
        ))}
      </ul>
      {items.length > 1 && (
        <div className="flex gap-2">
          <button type="button" disabled={busy} onClick={() => decide(all, true)} className="text-xs px-3 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-100 disabled:opacity-50">החזר את כולם</button>
          <button type="button" disabled={busy} onClick={() => decide(all, false)} className="text-xs px-3 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-100 disabled:opacity-50">אשר הוצאה לכולם</button>
        </div>
      )}
      {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
    </div>
  );
}

// "אחר כך" hides an alert until the browser tab is closed; it stays in the bell and in the round.
const LATER_KEY = "round-membership-later";

function laterIds() {
  try { return new Set(JSON.parse(sessionStorage.getItem(LATER_KEY) || "[]")); } catch { return new Set(); }
}

export function addLater(ids) {
  try { sessionStorage.setItem(LATER_KEY, JSON.stringify([...laterIds(), ...ids])); } catch { /* private window */ }
}

export function dueMembershipAlerts(alerts) {
  const later = laterIds();
  return (alerts || []).filter(a => !later.has(a.notification_id));
}

// The same school can be in several alerts of one round (left, came back, left again).
function byRound(alerts) {
  const out = {};
  for (const a of alerts) {
    const e = out[a.round_id] ||= { round_id: a.round_id, round_name: a.round_name, items: [] };
    for (const i of a.items) if (!e.items.some(x => x.school_id === i.school_id)) e.items.push(i);
  }
  return Object.values(out);
}

// The alerts of a round as one list, with the answers; onEmpty once nothing is left.
export function MembershipAlertsList({ alerts, onEmpty }) {
  const [decided, setDecided] = useState(() => new Set());
  const rounds = byRound(alerts)
    .map(r => ({ ...r, items: r.items.filter(i => !decided.has(`${r.round_id}|${i.school_id}`)) }))
    .filter(r => r.items.length);
  useEffect(() => { if (!rounds.length) onEmpty?.(); }, [rounds.length]);
  return (
    <div className="flex flex-col gap-4">
      {rounds.map(r => (
        <section key={r.round_id} aria-label={`סבב ${r.round_name}`} className="flex flex-col gap-2">
          <h3 className="text-sm font-bold text-slate-800">סבב: {r.round_name}</h3>
          <RoundMembershipList roundId={r.round_id} items={r.items}
            onDecided={ids => setDecided(prev => new Set([...prev, ...ids.map(id => `${r.round_id}|${id}`)]))} />
        </section>
      ))}
    </div>
  );
}

export default function RoundMembershipPopup({ alerts, onClose }) {
  function later() {
    addLater(alerts.map(a => a.notification_id));
    onClose();
  }
  const { ref, handleKeyDown } = useFocusTrap(later);
  return (
    <div className="fixed inset-0 z-[95] flex items-center justify-center bg-black/40 p-4" dir="rtl">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="round-membership-title" onKeyDown={handleKeyDown}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-xl max-h-[85vh] overflow-y-auto p-6 flex flex-col gap-3">
        <h2 id="round-membership-title" className="text-base font-bold text-slate-800">בתי ספר יצאו מהסבב כי הפרטים שלהם השתנו</h2>
        <p className="text-sm text-slate-600">
          הפרטים החדשים כבר לא מתאימים לסינון של הסבב, ולכן הם הוצאו ממנו: לא יישלחו אליהם תזכורות והקישורים שלהם נחסמו. פגישות שכבר נקבעו לא השתנו.
        </p>
        <MembershipAlertsList alerts={alerts} onEmpty={onClose} />
        <button type="button" onClick={later} className="self-end text-sm px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-50">אחליט אחר כך</button>
      </div>
    </div>
  );
}

// In the bell: the alert's own schools, live.
export function NotificationMembershipPanel({ notificationId }) {
  const [alerts, setAlerts] = useState(null);
  useEffect(() => {
    axios.get("/rounds/membership-alerts")
      .then(r => setAlerts((r.data || []).filter(a => a.notification_id === notificationId)))
      .catch(() => setAlerts([]));
  }, [notificationId]);
  if (!alerts) return <p role="status" className="text-sm text-slate-500">טוען...</p>;
  if (!alerts.length) return <p className="text-sm text-slate-600">כל בתי הספר בהתראה הזו כבר טופלו.</p>;
  return <MembershipAlertsList alerts={alerts} onEmpty={() => setAlerts([])} />;
}
