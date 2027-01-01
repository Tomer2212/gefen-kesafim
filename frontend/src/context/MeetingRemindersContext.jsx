import { createContext, useCallback, useContext, useEffect, useState } from "react";

const MeetingRemindersCtx = createContext(null);

export function MeetingRemindersProvider({ children }) {
  const [reminders, setReminders] = useState([]);
  const [activeKey, setActiveKey] = useState(null);
  const [userName, setUserName] = useState("");

  // When active popup is dismissed, auto-activate the first remaining
  useEffect(() => {
    if (!reminders.length) {
      setActiveKey(null);
    } else if (!reminders.some(r => r._key === activeKey)) {
      setActiveKey(reminders[0]._key);
    }
  }, [reminders, activeKey]);

  const addMeetingReminder = useCallback((m) => {
    const key = `reminder-${m.id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "reminder", _key: key }];
    });
    // First reminder becomes active; subsequent ones stack as collapsed headers
    setActiveKey(prev => prev ?? key);
  }, []);

  const addStatusReminder = useCallback((m) => {
    const key = `status-${m.id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "status", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "יש לך משימה" — fires alongside addMeetingReminder for the same meeting (see Sidebar.jsx),
  // keyed by meeting_id so it stacks as its own independent toast rather than replacing/merging
  // with the meeting reminder itself.
  const addTaskReminder = useCallback((m) => {
    const key = `task-${m.meeting_id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "task", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "שיחה עם מספר לא מוכר — לשייך לבית ספר?" — an unrecognised-number call the advisor made.
  // Keyed by call_id so each unknown call stacks as its own toast.
  const addCallAttribReminder = useCallback((m) => {
    const key = `call-attrib-${m.call_id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "call-attrib", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "לאיזה בית ספר שייכת השיחה?" — a call with a contact listed at several schools.
  // Keyed by call_id so each ambiguous call stacks as its own toast.
  const addAmbiguousCallReminder = useCallback((m) => {
    const key = `call-ambiguous-${m.call_id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "call-ambiguous", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "השיחה שלך קשורה לפגישה של X?" (meeting_call_questions) — keyed by the question.
  const addMeetingCallQuestionReminder = useCallback((q) => {
    const key = `meeting-call-q-${q.id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...q, _type: "meeting-call-question", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "X יעדים עודכנו אוטומטית לפי בדיקה" — an ephemeral popup (no bell entry) fired by
  // Sidebar polling when the goals automation changed something after a check. Keyed by the
  // backing notification id so each check's summary stacks as its own toast.
  const addGoalUpdateReminder = useCallback((m) => {
    const key = `goal-update-${m.id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "goal-update", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  // "הבדיקה עבור X הועלתה בהצלחה/נכשלה" — the "click and continue" completion popup for a
  // background check triggered from a meeting-files-arrived notification (see
  // NotificationsPage.jsx / run-check-from-uploads). Keyed by the backing notification id.
  const addReconciliationCompletedReminder = useCallback((m) => {
    const key = `reconciliation-${m.id}`;
    setReminders(prev => {
      if (prev.some(r => r._key === key)) return prev;
      return [...prev, { ...m, _type: "reconciliation-completed", _key: key }];
    });
    setActiveKey(prev => prev ?? key);
  }, []);

  const dismiss = useCallback((key) => {
    setReminders(prev => prev.filter(r => r._key !== key));
  }, []);

  return (
    <MeetingRemindersCtx.Provider value={{
      reminders, activeKey, setActiveKey,
      addMeetingReminder, addStatusReminder, addTaskReminder, addCallAttribReminder, addAmbiguousCallReminder,
      addMeetingCallQuestionReminder, addGoalUpdateReminder, addReconciliationCompletedReminder, dismiss,
      userName, setUserName,
    }}>
      {children}
    </MeetingRemindersCtx.Provider>
  );
}

export const useMeetingReminders = () => useContext(MeetingRemindersCtx);
