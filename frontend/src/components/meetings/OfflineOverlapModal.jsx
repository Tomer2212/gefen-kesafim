import { useFocusTrap } from "../../hooks/useFocusTrap";

// The server's 409 `offline_overlap` (schools_router._require_no_offline_overlap): a user reports
// any minute of offline work once — in any meeting of that day. Returns its detail, else null.
export function offlineOverlapOf(err) {
  const detail = err?.response?.data?.detail;
  return err?.response?.status === 409 && detail?.code === "offline_overlap" ? detail : null;
}

// Read-only notice — the report stays open so the hours can be fixed.
export default function OfflineOverlapModal({ overlap, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const place = overlap.same_meeting ? "בפגישה הזו" : <>בפגישה עם <b>{overlap.school_name}</b></>;
  const who = overlap.own ? "כבר דיווחת" : <><b>{overlap.user_name || "משתמש אחר"}</b> כבר דיווח/ה</>;
  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center p-4"
      style={{ background: "rgba(15,23,42,0.55)" }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="offline-overlap-title"
        onKeyDown={handleKeyDown}
        dir="rtl"
        className="glass-card rounded-2xl p-6 w-full max-w-md flex flex-col gap-4"
      >
        <h2 id="offline-overlap-title" className="font-bold text-slate-900 text-lg">הזמן הזה כבר דווח</h2>
        <p className="text-sm text-slate-700 leading-relaxed">
          {who} עבודה עצמאית {place} בין{" "}
          <b dir="ltr">{overlap.start_time}</b> ל-<b dir="ltr">{overlap.end_time}</b>.
          <br />
          אי אפשר לדווח על אותו זמן פעמיים, לכן יש לבחור שעות שלא חופפות לטווח הזה.
        </p>
        <button onClick={onClose} className="btn-blue text-sm px-4 py-2 self-start">סגור</button>
      </div>
    </div>
  );
}
