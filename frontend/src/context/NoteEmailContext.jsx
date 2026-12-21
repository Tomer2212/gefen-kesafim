import { createContext, useCallback, useContext, useRef, useState } from "react";

const NoteEmailCtx = createContext(null);

// "✉ שלח מייל" of a meeting note — the email windows (NoteEmailComposer) live app-wide, so an
// email being written survives navigating between pages, and can be minimized to the bottom.
// `version` bumps when an email was sent / a draft saved or deleted, so the notes window
// re-reads its "נשלח ל…" lines.
export function NoteEmailProvider({ children }) {
  const [emailWindows, setEmailWindows] = useState([]); // [{ id, context: "note" | "school", schoolId, meetingId, noteId, draftId, schoolName, noteHtml, surface, minimized }]
  const [version, setVersion] = useState(0);
  const idRef = useRef(0);

  const openNoteEmail = useCallback((info) => {
    setEmailWindows(prev => {
      // The same note / the same saved draft brings its open window back; a new card email
      // ("מייל חדש") always opens a window of its own.
      const keyOf = w => (w.context === "school" ? (w.draftId ? `d:${w.draftId}` : null) : `n:${w.noteId}`);
      const key = keyOf(info);
      const existing = key && prev.find(w => keyOf(w) === key);
      if (existing) return prev.map(w => (w.id === existing.id ? { ...w, minimized: false } : w));
      const id = ++idRef.current;
      // `stamp` names a new card email's crash backup until it becomes a saved draft.
      return [...prev, { id, minimized: false, stamp: `${Date.now()}-${id}`, ...info }];
    });
  }, []);

  const closeNoteEmail = useCallback((id) => {
    setEmailWindows(prev => prev.filter(w => w.id !== id));
  }, []);

  const setEmailMinimized = useCallback((id, minimized) => {
    setEmailWindows(prev => prev.map(w => (w.id === id ? { ...w, minimized } : w)));
  }, []);

  // A new card email that got saved (or a file attached) is that draft from now on — so opening
  // the draft from "טיוטות שמורות" brings this window back instead of a second editor of it.
  const setEmailDraftId = useCallback((id, draftId) => {
    setEmailWindows(prev => prev.map(w => (w.id === id ? { ...w, draftId } : w)));
  }, []);

  const bumpNoteEmails = useCallback(() => setVersion(v => v + 1), []);

  return (
    <NoteEmailCtx.Provider value={{ emailWindows, openNoteEmail, closeNoteEmail, setEmailMinimized, setEmailDraftId, version, bumpNoteEmails }}>
      {children}
    </NoteEmailCtx.Provider>
  );
}

export const useNoteEmail = () => useContext(NoteEmailCtx);
