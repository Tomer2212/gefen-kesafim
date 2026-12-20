import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { CallsTable, useCallsTableView } from "../calls/CallsTable";
import { linkAnswersPending, unlinkedCallPatch } from "../calls/CallRow";
import { localToday } from "../../lib/dailyDateRange";

// אזור אישי → ראשי → "שיחות": today's calls of the user (the "שיחות" tab's table), refreshed every
// minute while the page is visible so a call that just ended shows up.
export default function HomeCallsPanel({ onCount }) {
  const [calls, setCalls] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const tableView = useCallsTableView();
  const seqRef = useRef(0);

  async function load() {
    const seq = ++seqRef.current;
    const day = localToday();
    try {
      const res = await axios.get("/calls/my-calls", { params: { date_from: `${day}T00:00:00`, date_to: `${day}T23:59:59` } });
      if (seq !== seqRef.current) return;
      const list = res.data?.calls || [];
      setCalls(list);
      setError("");
      onCount?.(list.length);
    } catch (e) {
      if (seq !== seqRef.current) return;
      setError(e.response?.data?.detail || "שגיאה בשליפת שיחות — נסו לרענן");
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }

  useEffect(() => {
    load();
    const t = setInterval(() => { if (document.visibilityState === "visible") load(); }, 60000);
    return () => clearInterval(t);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Same as the "שיחות" tab: a card linked from a row joins the call's linked cards at once.
  function handleLinked(callId, card) {
    setCalls(prev => prev.map(c => (
      c.call_id === callId && !(c.linked_schools || []).some(x => x.id === card.id)
        ? { ...c, linked_schools: [...(c.linked_schools || []), card], pending_school_resolution: c.pending_school_resolution && !linkAnswersPending(c, card.id) }
        : c
    )));
  }

  function handleUnlinked(callId, cardId, reopened) {
    setCalls(prev => prev.map(c => (c.call_id === callId ? unlinkedCallPatch(c, cardId, reopened) : c)));
  }

  if (loading) return <div role="status" aria-label="טוען שיחות" className="text-sm text-slate-400">טוען...</div>;
  if (error) return <p role="alert" className="text-sm text-red-600">{typeof error === "string" ? error : "שגיאה בשליפת שיחות"}</p>;
  if (!calls.length) return <p className="text-sm text-slate-400 text-center py-6">אין שיחות היום עדיין</p>;
  return <CallsTable calls={calls} hideAdvisorColumn showMeetingColumn canManage={false} canLink onLinked={handleLinked} onUnlinked={handleUnlinked} view={tableView} />;
}
