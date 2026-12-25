import { useEffect, useState } from "react";
import axios from "axios";
import AttendanceCalendar from "../components/attendance/AttendanceCalendar";
import { currentMonthKey } from "../components/attendance/attendanceConstants";
import { exportAttendanceXlsx } from "../components/attendance/attendanceExport";
import useMyAttendance from "../components/attendance/useMyAttendance";

const UI_KEY = "personal_attendance_ui_state";

function loadUi() {
  try {
    const raw = sessionStorage.getItem(UI_KEY);
    if (raw) return JSON.parse(raw);
  } catch {
    /* ignore */
  }
  return {};
}

// טאב "שעון נוכחות" באזור האישי — המשתמש הנוכחי מדווח את הנוכחות שלו.
export default function PersonalAttendanceTab({ userName = "" }) {
  const [monthKey, setMonthKey] = useState(() => loadUi().monthKey || currentMonthKey());
  useEffect(() => {
    try {
      sessionStorage.setItem(UI_KEY, JSON.stringify({ monthKey }));
    } catch {
      /* ignore */
    }
  }, [monthKey]);

  const { entries, lock, loading, error, onSaveDay, onDeleteDay, onUploadFile, onDeleteFile, onDownloadFile } =
    useMyAttendance(monthKey);

  // The user turned the daily reminder off for themselves (the popup's "אל תזכירו לי יותר") —
  // this is where they come back to the attendance clock, so the way back on is offered here.
  const [reminderOff, setReminderOff] = useState(false);
  const [turningOn, setTurningOn] = useState(false);
  useEffect(() => {
    axios.get("/schools/users/me")
      .then((r) => setReminderOff(r.data?.notification_preferences?.notify_attendance_reminder === false))
      .catch(() => {});
  }, []);
  async function turnReminderOn() {
    setTurningOn(true);
    try {
      await axios.patch("/schools/users/me/notification-preferences", { notify_attendance_reminder: true });
      setReminderOff(false);
    } catch {
      /* stays as is — the button is still there to try again */
    } finally {
      setTurningOn(false);
    }
  }

  const headerExtra = (
    <>
    {reminderOff && (
      <div className="flex items-center gap-2 text-sm text-slate-600 bg-slate-50 border border-slate-200 rounded-lg px-3 py-1.5">
        <span>🔕 התזכורת היומית לשעון הנוכחות כבויה עבורך</span>
        <button type="button" onClick={turnReminderOn} disabled={turningOn}
          className="text-blue-700 font-medium hover:underline disabled:opacity-50">
          {turningOn ? "מדליק..." : "הדלק שוב"}
        </button>
      </div>
    )}
    <button
      type="button"
      onClick={() =>
        exportAttendanceXlsx({
          month: monthKey,
          users: [{ name: userName, entries }],
          filenamePrefix: "שעון_נוכחות_שלי",
        })
      }
      className="text-sm px-3 py-1.5 rounded-lg bg-green-50 text-green-700 border border-green-200 hover:bg-green-100"
    >
      ייצוא לאקסל — החודש הזה
    </button>
    </>
  );

  return (
    <AttendanceCalendar
      monthKey={monthKey}
      onMonthChange={setMonthKey}
      entries={entries}
      lock={lock}
      loading={loading}
      error={error}
      onSaveDay={onSaveDay}
      onDeleteDay={onDeleteDay}
      onUploadFile={onUploadFile}
      onDeleteFile={onDeleteFile}
      onDownloadFile={onDownloadFile}
      headerExtra={headerExtra}
    />
  );
}
