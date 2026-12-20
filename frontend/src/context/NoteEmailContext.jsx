import { createContext, useCallback, useContext, useRef, useState } from "react";

const NoteEmailCtx = createContext(null);

// "✉ שלח מייל" of a meeting note — the email windows (NoteEmailComposer) live app-wide, so an
// email being written survives navigating between pages, and can be minimized to the bottom.
// `version` bumps when an email was sent / a draft saved or deleted, so the notes window
// re-reads its "נשלח ל…" lines.
export function NoteEmailProvider({ children }) {
  const [emailWindows, setEmailWindows] = useState([]); // [{ id, schoolId, meetingId, noteId, schoolName, noteHtml, minimized }]
  const [version, setVersion] = useState(0);
  const idRef = useRef(0);

  const openNoteEmail = useCallback((info) => {
    setEmailWindows(prev => {
      const existing = prev.find(w => w.noteId === info.noteId);
      if (existing) return prev.map(w => (w.id === existing.id ? { ...w, minimized: false } : w));
      const id = ++idRef.current;
      return [...prev, { id, minimized: false, ...info }];
    });
  }, []);

  const closeNoteEmail = useCallback((id) => {
    setEmailWindows(prev => prev.filter(w => w.id !== id));
  }, []);

  const setEmailMinimized = useCallback((id, minimized) => {
    setEmailWindows(prev => prev.map(w => (w.id === id ? { ...w, minimized } : w)));
  }, []);

  const bumpNoteEmails = useCallback(() => setVersion(v => v + 1), []);

  return (
    <NoteEmailCtx.Provider value={{ emailWindows, openNoteEmail, closeNoteEmail, setEmailMinimized, version, bumpNoteEmails }}>
      {children}
    </NoteEmailCtx.Provider>
  );
}

export const useNoteEmail = () => useContext(NoteEmailCtx);
