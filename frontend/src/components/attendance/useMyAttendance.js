import { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";

// The caller's own attendance of one month (/attendance/my) + every action on it. Shared by the
// "שעון נוכחות" tab of אזור אישי and the daily "ימים שטרם מולאו" popup, so both save the same way.
export default function useMyAttendance(monthKey) {
  const [entries, setEntries] = useState([]);
  const [lock, setLock] = useState({ locked: false });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const reqRef = useRef(0);

  const load = useCallback(async (mk) => {
    if (!mk) return;
    const rid = ++reqRef.current;
    setLoading(true);
    setError("");
    try {
      const res = await axios.get("/attendance/my", { params: { month: mk } });
      if (rid !== reqRef.current) return;
      setEntries(res.data.entries || []);
      setLock(res.data.lock || { locked: false });
    } catch (err) {
      if (rid !== reqRef.current) return;
      setError(err?.response?.data?.detail || "טעינת הנתונים נכשלה");
    } finally {
      if (rid === reqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    load(monthKey);
  }, [monthKey, load]);

  function upsertLocal(entry) {
    setEntries((prev) => {
      const rest = prev.filter((e) => e.entry_date !== entry.entry_date);
      return [...rest, entry].sort((a, b) => a.entry_date.localeCompare(b.entry_date));
    });
  }

  const onSaveDay = useCallback(async (date, patch) => {
    try {
      const res = await axios.put(`/attendance/my/${date}`, patch);
      upsertLocal(res.data);
    } catch (err) {
      setError(err?.response?.data?.detail || "השמירה נכשלה");
      load(monthKey);
    }
  }, [monthKey, load]);

  const onDeleteDay = useCallback(async (date) => {
    try {
      await axios.delete(`/attendance/my/${date}`);
      setEntries((prev) => prev.filter((e) => e.entry_date !== date));
    } catch (err) {
      setError(err?.response?.data?.detail || "המחיקה נכשלה");
      load(monthKey);
    }
  }, [monthKey, load]);

  const onUploadFile = useCallback(async (date, file) => {
    const fd = new FormData();
    fd.append("file", file);
    await axios.post(`/attendance/my/${date}/files`, fd);
    await load(monthKey);
  }, [monthKey, load]);

  const onDeleteFile = useCallback(async (date, fileId) => {
    await axios.delete(`/attendance/my/${date}/files/${fileId}`);
    await load(monthKey);
  }, [monthKey, load]);

  const onDownloadFile = useCallback(async (date, fileRec) => {
    const res = await axios.get(`/attendance/my/${date}/files/${fileRec.id}`, {
      responseType: "blob",
    });
    const url = URL.createObjectURL(res.data);
    const a = document.createElement("a");
    a.href = url;
    a.download = fileRec.filename || "file";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }, []);

  return { entries, lock, loading, error, onSaveDay, onDeleteDay, onUploadFile, onDeleteFile, onDownloadFile };
}
