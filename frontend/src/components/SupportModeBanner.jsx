import { useState } from "react";
import { getSupportOrg, exitSupportOrg } from "../lib/supportMode";

// Shown only in the superadmin's own browser tab while in support mode — the org never sees it.
export default function SupportModeBanner() {
  const [org] = useState(getSupportOrg);
  const [leaving, setLeaving] = useState(false);
  if (!org) return null;
  return (
    <div dir="rtl" role="status"
         className="fixed top-2 left-1/2 -translate-x-1/2 z-[10000] flex items-center gap-3 rounded-xl bg-red-600 text-white text-sm px-4 py-1.5 shadow-lg">
      <span>
        מצב תמיכה — <span className="font-bold">{org.name || "ארגון"}</span>
        <span className="text-red-100"> · כל שינוי יירשם כ"מערכת"</span>
      </span>
      <button type="button" disabled={leaving}
              onClick={() => { setLeaving(true); exitSupportOrg(); }}
              className="rounded-lg bg-white text-red-700 font-semibold px-3 py-0.5 hover:bg-red-50 disabled:opacity-60">
        {leaving ? "יוצא..." : "יציאה"}
      </button>
    </div>
  );
}
