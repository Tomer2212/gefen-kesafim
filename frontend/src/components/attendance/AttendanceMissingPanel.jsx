import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import AttendanceTable from "./AttendanceTable";
import AttendanceNotesModal from "./AttendanceNotesModal";
import AttendanceFilesModal from "./AttendanceFilesModal";
import useMyAttendance from "./useMyAttendance";
import { HEBREW_MONTHS, buildMonthDays, isDayFilled, monthKeyLabel } from "./attendanceConstants";

// The working days the caller hasn't filled (GET /attendance/my/missing — the same rule as the
// daily reminder): this month up to yesterday, or on the 1st the whole previous month (its final
// reminder). Rows of the regular attendance table; the list stays fixed while open — a day filled
// here gets ✓ and stays put. Used by the daily popup and by the bell row (`month` = the month the
// reminder asked about; none = the server's choice for today).
export default function AttendanceMissingPanel({ month = null, onEmpty, onRemainingChange, onLoaded }) {
  const [missing, setMissing] = useState(null); // {month, days, locked}
  const [loadError, setLoadError] = useState("");
  const [notesModal, setNotesModal] = useState(null);
  const [filesModal, setFilesModal] = useState(null);

  useEffect(() => {
    let alive = true;
    axios.get("/attendance/my/missing", month ? { params: { month } } : undefined)
      .then((res) => {
        if (!alive) return;
        setMissing(res.data);
        onLoaded?.(res.data);
        if (!(res.data?.days || []).length) onEmpty?.();
      })
      .catch((err) => alive && setLoadError(err?.response?.data?.detail || "טעינת הימים נכשלה"));
    return () => { alive = false; };
  }, [month]); // eslint-disable-line react-hooks/exhaustive-deps

  const att = useMyAttendance(missing?.month || null);

  const days = useMemo(() => {
    if (!missing?.month) return [];
    const wanted = new Set(missing.days || []);
    // Every listed day is a working day of the user — no weekend shading / empty type.
    return buildMonthDays(missing.month).filter((d) => wanted.has(d.date)).map((d) => ({ ...d, isWeekend: false }));
  }, [missing]);

  const entriesByDate = useMemo(() => {
    const m = {};
    for (const e of att.entries) m[e.entry_date] = e;
    return m;
  }, [att.entries]);

  const doneDates = useMemo(
    () => new Set(days.filter((d) => isDayFilled(entriesByDate[d.date])).map((d) => d.date)),
    [days, entriesByDate],
  );
  const remaining = days.length - doneDates.size;

  useEffect(() => {
    if (missing && !att.loading) onRemainingChange?.(remaining);
  }, [remaining, missing, att.loading]); // eslint-disable-line react-hooks/exhaustive-deps

  function dateLabel(dateStr) {
    if (!dateStr) return "";
    const [y, mo, d] = dateStr.split("-");
    return `${Number(d)} ${HEBREW_MONTHS[Number(mo) - 1]} ${y}`;
  }

  function saveNotes(dateStr, text) {
    const e = entriesByDate[dateStr] || {};
    att.onSaveDay(dateStr, {
      day_type: e.day_type || "work_home",
      start_time: e.start_time || null,
      end_time: e.end_time || null,
      notes: text || null,
      km: e.km ?? null,
    });
    setNotesModal(null);
  }

  if (loadError) return <div role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{loadError}</div>;
  if (!missing || (att.loading && !att.entries.length)) {
    return <div role="status" aria-label="טוען ימים שטרם מולאו" className="text-sm text-slate-400 py-6 text-center">טוען…</div>;
  }
  if (!days.length) {
    return <p className="text-sm text-green-700 bg-green-50 rounded-lg px-3 py-2">כל הימים של החודש מולאו ✓</p>;
  }

  const readOnly = att.lock?.locked;
  return (
    <div className="flex flex-col gap-2">
      {missing.final && (
        <div role="alert" className="text-sm font-semibold text-red-800 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
          ⚠ זו התזכורת האחרונה שתקבלו על {monthKeyLabel(missing.month, HEBREW_MONTHS)}. החודש עובר עכשיו למחלקת השכר —
          מלאו את כל הימים החסרים לפני שתתחילו לעבוד.
        </div>
      )}
      <p className="text-sm text-slate-600" role="status">
        {remaining === 0
          ? "הכל מולא ✓ אפשר לסגור את החלון."
          : `נותרו ${remaining} מתוך ${days.length} ימים. "עבודה מהבית" או "שטח" צריכים שעת התחלה ושעת סיום.`}
      </p>
      {att.error && <div role="alert" className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{att.error}</div>}
      {/* A real height (rows, capped), so only the rows scroll and the headers stay sticky. */}
      <div style={{ height: `min(55vh, ${days.length * 46 + 50}px)` }}>
        <AttendanceTable
          days={days}
          entriesByDate={entriesByDate}
          readOnly={readOnly}
          onSaveDay={att.onSaveDay}
          onDeleteDay={att.onDeleteDay}
          onOpenNotes={(day) => setNotesModal({ date: day.date })}
          onOpenFiles={(day) => setFilesModal({ date: day.date })}
          doneDates={doneDates}
        />
      </div>

      {(notesModal || filesModal) && createPortal(
        // Above the popup, and Esc closes only this window (React bubbles through portals).
        <div className="relative z-[70]" onKeyDown={(e) => e.stopPropagation()}>
          {notesModal && (
            <AttendanceNotesModal
              dateLabel={dateLabel(notesModal.date)}
              value={entriesByDate[notesModal.date]?.notes || ""}
              readOnly={readOnly}
              onSave={(text) => saveNotes(notesModal.date, text)}
              onClose={() => setNotesModal(null)}
            />
          )}
          {filesModal && (
            <AttendanceFilesModal
              dateLabel={dateLabel(filesModal.date)}
              files={entriesByDate[filesModal.date]?.files || []}
              readOnly={readOnly}
              onUpload={(file) => att.onUploadFile(filesModal.date, file)}
              onDelete={(fileId) => att.onDeleteFile(filesModal.date, fileId)}
              onDownload={(fileRec) => att.onDownloadFile(filesModal.date, fileRec)}
              onClose={() => setFilesModal(null)}
            />
          )}
        </div>,
        document.body,
      )}
    </div>
  );
}
