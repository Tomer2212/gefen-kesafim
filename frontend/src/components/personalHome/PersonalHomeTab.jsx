import { useState } from "react";
import RoundQuadrants, { useQuadrantLayout } from "../rounds/RoundQuadrants";
import PersonalCalendarPanel from "./PersonalCalendarPanel";
import HomeCallsPanel from "./HomeCallsPanel";
import HomeTasksPanel from "./HomeTasksPanel";
import PersonalNotesPanel from "./PersonalNotesPanel";

// אזור אישי → "ראשי": the user's day at a glance — יומן (top right), שיחות (top left), משימות
// (bottom right), פתקים (bottom left), in the round dashboard's resizable four-panel layout (sizes,
// hidden panels and the panels' places — swapped by dragging a title — kept per browser).
export default function PersonalHomeTab({ userId, role, callsEnabled }) {
  const quad = useQuadrantLayout("personalHomeLayout");
  const [taskCount, setTaskCount] = useState(null);
  const [callCount, setCallCount] = useState(null);

  const titled = (text, count) => (count === null ? text : `${text} (${count})`);
  const panels = [
    {
      key: "calendar", title: "יומן",
      body: <PersonalCalendarPanel userId={userId} role={role} callsEnabled={callsEnabled} />,
    },
    {
      key: "calls", title: titled("שיחות היום", callsEnabled ? callCount : null),
      // callsEnabled: null = not known yet (no "not configured" flash while the page checks).
      body: callsEnabled === null
        ? <div role="status" aria-label="טוען שיחות" className="text-sm text-slate-400">טוען...</div>
        : callsEnabled
          ? <HomeCallsPanel onCount={setCallCount} />
          : <p className="text-sm text-slate-400 text-center py-6">חיבור לשיחות (VOICENTER / EXM) לא הוגדר בארגון.</p>,
    },
    {
      key: "tasks", title: titled("משימות פעילות", taskCount),
      body: <HomeTasksPanel onCount={setTaskCount} />,
    },
    { key: "notes", title: "פתקים", body: <PersonalNotesPanel /> },
  ];
  return <RoundQuadrants control={quad} panels={panels} swappable />;
}
