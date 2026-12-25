import { useState } from "react";

const TYPE_LABELS = { gefen: "גפן", current: "שוטף", gefen_current: "גפן+שוטף", district: "מחוז", takuma: "תקומה" };
const ROLE_LABELS = { principal: "מנהל/ת", secretary: "מנהלנ/ית", finance_contact: "אחראי/ת כספים", meeting_coordinator: "מתאם/ת פגישות" };

// /tasks/meetings/check's participants_fallback — per meeting type, the schools invited by
// "עדיפות 2" (no fixed participants on their card). Shared by the wizard's notice and
// TaskMeetingResolutionModal.
export function ParticipantsFallbackList({ groups }) {
  return (
    <div className="flex flex-col gap-2 text-sm">
      {(groups || []).map(g => <FallbackGroup key={g.meeting_service_type} group={g} />)}
    </div>
  );
}

function FallbackGroup({ group }) {
  const [open, setOpen] = useState(false);
  const listId = `fallback-${group.meeting_service_type}`;
  const roles = (group.roles || []).map(r => ROLE_LABELS[r] || r).join(", ");
  return (
    <div className="border border-slate-200 rounded-lg px-3 py-2">
      <button type="button" aria-expanded={open} aria-controls={listId} onClick={() => setOpen(o => !o)}
        className="w-full flex items-center justify-between gap-2 text-right">
        <span>
          <b>פגישת {TYPE_LABELS[group.meeting_service_type] || group.meeting_service_type}:</b>{" "}
          ל-{group.schools.length} בתי ספר לא הוגדרו משתתפים קבועים — יוזמנו לפי עדיפות 2: {roles}
        </span>
        <span aria-hidden="true">{open ? "▴" : "▾"}</span>
      </button>
      {open && (
        <ul id={listId} className="mt-2 list-disc pr-5 text-slate-700">
          {group.schools.map(s => <li key={s.school_id}>{s.school_name}</li>)}
        </ul>
      )}
    </div>
  );
}
