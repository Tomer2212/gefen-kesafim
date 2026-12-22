import { useEffect, useState } from "react";
import axios from "axios";
import { useNavigate } from "react-router-dom";
import { adoptDirectorySchool } from "../lib/directory";
import { isDirectoryEnabled } from "./meetings/SchoolPickerCell";

// "הוסף בית ספר ידנית": a symbol typed by hand that the national directory knows. Instead of
// typing everything again (and getting a card without the directory's details), the user can
// continue from that school's card — opened in onboarding mode, details already filled in.
// Shared by AddSchoolPage and the admin add modal.
export default function DirectorySymbolHint({ symbol }) {
  const navigate = useNavigate();
  const [match, setMatch] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    setMatch(null);
    setError(null);
    const sym = String(symbol || "").trim();
    if (!/^\d{5,6}$/.test(sym)) return undefined;
    let cancelled = false;
    const timer = setTimeout(async () => {
      if (!(await isDirectoryEnabled())) return;
      try {
        const res = await axios.get("/directory/picker", { params: { q: sym } });
        // "met" rows are the org's own directory copies ({id, name, symbol, city}) — the card exists.
        const met = (res.data?.met || []).map(m => ({ ...m, school_id: m.id, tag: "none" }));
        const all = [...met, ...(res.data?.items || [])];
        const found = all.find(i => String(i.symbol || "").trim() === sym);
        if (!cancelled) setMatch(found || null);
      } catch {
        // A hint only — a failed lookup leaves the manual add as it was.
      }
    }, 400);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [symbol]);

  if (!match) return null;
  const isClient = match.tag === "client";

  async function openCard() {
    setBusy(true);
    setError(null);
    try {
      const schoolId = match.school_id || await adoptDirectorySchool(match.directory_id);
      navigate(isClient ? `/school/${schoolId}` : `/school/${schoolId}?onboard=1`);
    } catch {
      setError("פתיחת הכרטיס נכשלה — נסו שוב");
      setBusy(false);
    }
  }

  return (
    <div role="status" className="mt-1.5 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-2 text-xs text-slate-700 space-y-1.5">
      <p>
        {isClient ? "בית ספר זה כבר ברשימת הלקוחות שלכם" : "בית ספר זה קיים במאגר בתי הספר"}
        {" — "}<b>{match.name}</b>{match.city ? `, ${match.city}` : ""}.
        {!isClient && " במקום להקליד את כל הפרטים, אפשר להמשיך מהכרטיס שלו — הפרטים שהמאגר מכיר כבר ממולאים בו."}
      </p>
      <button type="button" onClick={openCard} disabled={busy}
        className="px-2.5 py-1 rounded-lg font-medium bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
        {busy ? "פותח..." : isClient ? "מעבר לכרטיס בית הספר" : "המשך מהכרטיס שלו"}
      </button>
      {error && <p role="alert" className="text-red-600">{error}</p>}
    </div>
  );
}
