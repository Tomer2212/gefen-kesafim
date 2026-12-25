import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { useNoteEmail } from "../../context/NoteEmailContext";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import RecipientChipsInput, { chipText, isValidEmail } from "./RecipientChipsInput";
import { plainTextToHtml, RichNoteView } from "./RichNoteView";
import { EditorBoundary, formatTime } from "./noteDialogs";
import { findNewSchoolEmailBackups, noteEmailBackupKey, readNoteEmailBackup, removeDraft, writeNoteEmailBackup } from "./meetingNoteDrafts";
import { EmailSettingsDialog } from "./EmailSettings";
import {
  SIGNATURE_EXTENSIONS, addSignatureToEditor, hasSignatureBlock, removeSignatureFromEditor, withSignature,
} from "./emailSignature";
import { renderSubject } from "../../constants/emailSubject";

// A Gmail-like "new email" window, docked at the bottom of the screen and mounted app-wide
// (App.jsx), so it stays open (or minimized) while moving between pages. Sent ONLY from the
// caller's own mailbox through the org's mail provider (today Microsoft — backend/mail_providers.py,
// routers/note_emails_router.py) — the window shows that address as "מאת". Two contexts:
// - "note": "✉ שלח מייל" of a meeting note — starts from the note's text, one draft per note;
// - "school": ✉ of a card's "אנשי קשר" — starts empty, any number of drafts (`draftId`).
// The user's own settings (EmailSettings.jsx): a subject template (note emails), a signature added
// to a NEW email (a block the "הוסף חתימה" checkbox removes / restores) and text templates
// inserted at the cursor ("תבניות").

const RichNoteEditor = lazy(() => import("./RichNoteEditor").then(m => ({ default: m.RichNoteEditor })));

const WIDTH = 600;
const HEIGHT = 640;
const MIN_WIDTH = 440;
const MIN_HEIGHT = 380;
const MIN_EDITOR_HEIGHT = 140;
const GAP = 12;
const MAXIMIZED_MARGIN = 8;

// Resize grips on every edge and corner (like the meeting-notes window).
const RESIZE_GRIPS = [
  { dir: "n", cursor: "ns-resize", style: { top: 0, left: 14, right: 14, height: 6 } },
  { dir: "s", cursor: "ns-resize", style: { bottom: 0, left: 14, right: 14, height: 6 } },
  { dir: "e", cursor: "ew-resize", style: { right: 0, top: 14, bottom: 14, width: 6 } },
  { dir: "w", cursor: "ew-resize", style: { left: 0, top: 14, bottom: 14, width: 6 } },
  { dir: "ne", cursor: "nesw-resize", style: { top: 0, right: 0, width: 14, height: 14 } },
  { dir: "nw", cursor: "nwse-resize", style: { top: 0, left: 0, width: 14, height: 14 } },
  { dir: "se", cursor: "nwse-resize", style: { bottom: 0, right: 0, width: 14, height: 14 } },
  { dir: "sw", cursor: "nesw-resize", style: { bottom: 0, left: 0, width: 14, height: 14 } },
];

// Opens docked at the bottom (Gmail-like), next to any other open email window.
function initialRect(slot) {
  const w = Math.min(WIDTH, window.innerWidth - 32);
  const h = Math.min(HEIGHT, window.innerHeight - 16);
  const x = Math.min(16 + Math.max(0, slot) * (w + GAP), Math.max(0, window.innerWidth - w - 16));
  return { x, y: Math.max(8, window.innerHeight - h), w, h };
}
const PILL_WIDTH = 280;
const BACKUP_DELAY = 500;
const SENT_CLOSE_DELAY = 1800;

function mbLabel(bytes) {
  return `${(bytes / 1_000_000).toFixed(1).replace(/\.0$/, "")}MB`;
}

function formatBytes(n) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}MB`;
  return `${Math.max(1, Math.round(n / 1000))}KB`;
}

function apiMessage(err, fallback) {
  const d = err?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  return fallback;
}

export default function NoteEmailComposerHost() {
  const ctx = useNoteEmail();
  const windows = ctx?.emailWindows || [];
  const open = windows.filter(w => !w.minimized);
  const minimized = windows.filter(w => w.minimized);
  return (
    <>
      {windows.map(w => (
        <NoteEmailComposer key={w.id} win={w}
          slot={w.minimized ? minimized.indexOf(w) : open.indexOf(w)} />
      ))}
    </>
  );
}

function NoteEmailComposer({ win, slot }) {
  const { id, schoolId, meetingId, noteId, schoolName, minimized } = win;
  const isSchool = win.context === "school";
  const { emailWindows, closeNoteEmail, setEmailMinimized, setEmailDraftId, bumpNoteEmails } = useNoteEmail();
  const noteBase = `/schools/${schoolId}/meetings/${meetingId}/note-email`;
  const schoolBase = `/schools/${schoolId}/school-email`;
  const surfaceHeaders = win.surface ? { headers: { "X-Client-Surface": win.surface } } : undefined;
  const [draftId, setDraftIdState] = useState(win.draftId || null); // "school" only
  const draftIdRef = useRef(win.draftId || null);
  function setDraftId(value) {
    if (value === draftIdRef.current) return;
    draftIdRef.current = value;
    setDraftIdState(value);
    setEmailDraftId(id, value);
  }
  // A card email's crash backup: per saved draft, or — while still new — per window (`stamp`),
  // so two "מייל חדש" windows never take each other's text.
  const schoolBackupName = d => `school:${schoolId}:${d || `new:${win.stamp}`}`;

  const [options, setOptions] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [userId, setUserId] = useState(null);
  const [to, setTo] = useState([]);
  const [cc, setCc] = useState([]);
  const [subject, setSubject] = useState("");
  const [editorInit, setEditorInit] = useState({ key: 0, html: "" });
  const [html, setHtml] = useState("");
  const [attachments, setAttachments] = useState([]);
  const [uploading, setUploading] = useState(0);
  const [hasServerDraft, setHasServerDraft] = useState(false);
  const [notice, setNotice] = useState(null); // { text, canRestart }
  const [dirty, setDirty] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);
  const [savedAt, setSavedAt] = useState(null);
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(null);
  const [error, setError] = useState("");
  const [rect, setRect] = useState(() => initialRect(slot));
  const [editorHeight, setEditorHeight] = useState(240);
  const [ask, setAsk] = useState(null); // "close" | "delete"
  const [dragOver, setDragOver] = useState(false);
  const [missingField, setMissingField] = useState(null); // see `shownBlock`
  const [sigOn, setSigOn] = useState(false); // the body has the signature block
  const [settingsDialog, setSettingsDialog] = useState(null); // section id of EmailSettingsDialog
  const [templatesOpen, setTemplatesOpen] = useState(false);
  const [templates, setTemplates] = useState(null);
  const [templatesError, setTemplatesError] = useState("");
  const editorRef = useRef(null);
  const createdHereRef = useRef(false); // the server draft exists only because a file was attached here
  const addedKeysRef = useRef([]); // files attached in this window since the draft was last saved
  const sendingRef = useRef(false); // a second click / Ctrl+Enter before the first send re-renders
  const editorAreaRef = useRef(null);
  const dragRef = useRef(null);
  const maximizedRef = useRef(null);
  const backupTimerRef = useRef(null);
  const fileInputRef = useRef(null);
  const stateRef = useRef({});
  const windowsRef = useRef([]);
  windowsRef.current = (emailWindows || []).filter(w => w.id !== id);
  stateRef.current = { to, cc, subject, html };

  const backupKey = !userId ? null
    : isSchool ? noteEmailBackupKey(userId, schoolBackupName(draftId)) : noteEmailBackupKey(userId, noteId);
  // Read when the delayed backup is written: a new email may have become a saved draft meanwhile
  // (a file attached), and its text must then go under the draft's key, never the "new" one.
  const backupKeyRef = useRef(null);
  backupKeyRef.current = backupKey;

  // The server calls of each context, so the rest of the window doesn't care which one it is.
  const api = isSchool ? {
    load: async () => {
      const [{ data }, draftRes] = await Promise.all([
        axios.get(`${schoolBase}/options`),
        draftIdRef.current ? axios.get(`${schoolBase}/drafts/${draftIdRef.current}`) : Promise.resolve(null),
      ]);
      return { ...data, draft: draftRes?.data?.draft || null };
    },
    saveDraft: async body => {
      if (draftIdRef.current) return axios.put(`${schoolBase}/drafts/${draftIdRef.current}`, body);
      const res = await axios.post(`${schoolBase}/drafts`, body);
      setDraftId(res.data.draft.id);
      return res;
    },
    deleteDraft: () => (draftIdRef.current ? axios.delete(`${schoolBase}/drafts/${draftIdRef.current}`) : Promise.resolve()),
    upload: async form => {
      if (draftIdRef.current) form.append("draft_id", draftIdRef.current);
      const res = await axios.post(`${schoolBase}/attachments`, form);
      setDraftId(res.data.draft_id);
      return res;
    },
    removeAttachment: key => axios.delete(`${schoolBase}/attachments`, { params: { draft_id: draftIdRef.current, key } }),
    send: body => axios.post(`${schoolBase}/send`, { ...body, draft_id: draftIdRef.current }, surfaceHeaders),
  } : {
    load: async () => (await axios.get(`${noteBase}/options`, { params: { note_id: noteId } })).data,
    saveDraft: body => axios.put(`${noteBase}/draft`, { note_id: noteId, ...body }),
    deleteDraft: () => axios.delete(`${noteBase}/draft`, { params: { note_id: noteId } }),
    upload: form => { form.append("note_id", noteId); return axios.post(`${noteBase}/attachments`, form); },
    removeAttachment: key => axios.delete(`${noteBase}/attachments`, { params: { note_id: noteId, key } }),
    send: body => axios.post(`${noteBase}/send`, { note_id: noteId, ...body }, surfaceHeaders),
  };

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.load(), axios.get("/schools/users/me")]).then(([data, { data: me }]) => {
      if (cancelled) return;
      setOptions(data);
      setUserId(me?.id || null);
      const key = !me?.id ? null
        : isSchool ? noteEmailBackupKey(me.id, schoolBackupName(draftIdRef.current)) : noteEmailBackupKey(me.id, noteId);
      let backup = key ? readNoteEmailBackup(key) : null;
      // A new card email: take over a new email left unsaved by a closed tab / crash — never one
      // that another open window is still writing.
      if (isSchool && !draftIdRef.current && me?.id && !backup) {
        const busyStamps = new Set(windowsRef.current.map(w => w.stamp));
        const orphan = findNewSchoolEmailBackups(me.id, schoolId).find(b => !busyStamps.has(b.stamp));
        if (orphan) {
          removeDraft(orphan.key);
          backup = orphan;
          writeNoteEmailBackup(key, orphan);
        }
      }
      const d = data.draft;
      const sig = data.signature;
      // A NEW email gets the user's signature (when they asked for it); a draft / a restored backup
      // keeps what it has.
      const baseHtml = isSchool ? "" : (win.noteHtml || data.note_html || plainTextToHtml(data.note_text || ""));
      const startHtml = sig?.html && sig.auto ? withSignature(baseHtml, sig.html) : baseHtml;
      const startSubject = isSchool ? "" : data.default_subject;
      let start = d
        ? { to: d.to, cc: d.cc, subject: d.subject ?? startSubject, html: d.body_html ?? startHtml }
        : { to: [], cc: [], subject: startSubject, html: startHtml };
      let isDirty = false;
      const backupNewer = backup && (!d || backup.at > Date.parse(d.updated_at || 0));
      if (backupNewer) {
        start = { to: backup.to || [], cc: backup.cc || [], subject: backup.subject ?? start.subject, html: backup.html ?? start.html };
        isDirty = true;
      }
      setTo(start.to);
      setCc(start.cc);
      setSubject(start.subject || "");
      setHtml(start.html || "");
      setSigOn(hasSignatureBlock(start.html));
      setEditorInit({ key: Date.now(), html: start.html || "" });
      setAttachments(d?.attachments || []);
      setHasServerDraft(!!d);
      setDirty(isDirty);
      if (backupNewer) setNotice({ text: "שוחזרו שינויים שלא נשמרו מהפעם הקודמת.", canRestart: !isSchool });
      else if (d) setNotice({ text: `נפתחה טיוטה שנשמרה ב-${new Date(d.updated_at).toLocaleDateString("he-IL", { day: "2-digit", month: "2-digit" })} ${formatTime(new Date(d.updated_at))}.`, canRestart: !isSchool });
      if (d?.error) setError(d.error);
    }).catch(err => {
      if (!cancelled) setLoadError(apiMessage(err, "טעינת חלון המייל נכשלה"));
    });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [schoolId, meetingId, noteId]);

  useEffect(() => () => clearTimeout(backupTimerRef.current), []);

  // Once a new card email is a saved draft (saved, or a file attached), its "new" backup goes —
  // otherwise a later "מייל חדש" would offer this email's text as unsaved.
  useEffect(() => {
    if (isSchool && draftId && userId) removeDraft(noteEmailBackupKey(userId, schoolBackupName(null)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftId, userId]);

  useEffect(() => {
    if (!dirty) return;
    function onBeforeUnload(e) { e.preventDefault(); e.returnValue = ""; }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  function changed(patch = {}) {
    setDirty(true);
    setError("");
    clearTimeout(backupTimerRef.current);
    backupTimerRef.current = setTimeout(() => {
      if (backupKeyRef.current) writeNoteEmailBackup(backupKeyRef.current, { ...stateRef.current, ...patch });
    }, BACKUP_DELAY);
  }

  const limits = options?.limits || { max_attachments_bytes: 2_800_000, max_attachments: 10, extensions: [] };
  const totalBytes = attachments.reduce((s, a) => s + (a.size || 0), 0);
  const invalid = [...to, ...cc].filter(r => !isValidEmail(r.email));
  const senderEmail = options?.sender?.email;
  // What still stops sending, and the field it belongs to. The send button stays clickable: a
  // click shows the reason under that field (red frame + focus) instead of a silent grey button.
  const block = !options ? null :
    !options.available ? { field: "general", text: "הארגון אינו מחובר ל-Microsoft, ולכן לא ניתן לשלוח מייל מהמערכת." }
    : !senderEmail ? { field: "general", text: "לא נמצאה כתובת מייל למשתמש שלך — יש לעדכן אותה בפרופיל." }
    : !to.length ? { field: "to", text: "בחרו לפחות נמען אחד — לחיצה על איש קשר למטה, או הקלדת שם ובחירה מהרשימה שנפתחת / הקלדת כתובת מייל" }
    : invalid.length ? {
      field: to.some(r => !isValidEmail(r.email)) ? "to" : "cc",
      text: "יש לתקן או להסיר כתובות לא תקינות (מסומנות באדום)",
    }
    : !subject.trim() ? { field: "subject", text: "יש למלא נושא" }
    : to.length + cc.length > (limits.max_recipients || 30) ? { field: "to", text: `ניתן לשלוח לעד ${limits.max_recipients || 30} נמענים` }
    : totalBytes > limits.max_attachments_bytes ? { field: "general", text: `הקבצים גדולים מדי לשליחה במייל (עד ${mbLabel(limits.max_attachments_bytes)} בסך הכול) — יש להסיר קובץ` }
    : null;
  const blockReason = uploading ? "ממתין לסיום העלאת הקבצים…" : (block?.text || "");
  // The field marked after a blocked send — cleared by itself once that field is fixed.
  const shownBlock = block && missingField === block.field ? block : null;
  const busy = sending || savingDraft || !!sent;

  function payload() {
    return { to, cc, subject, body_html: html };
  }

  async function saveDraft() {
    if (busy) return false;
    setSavingDraft(true);
    setError("");
    try {
      const oldKey = backupKey;
      await api.saveDraft(payload());
      clearTimeout(backupTimerRef.current);
      if (oldKey) removeDraft(oldKey);
      createdHereRef.current = false;
      addedKeysRef.current = [];
      setHasServerDraft(true);
      setDirty(false);
      setSavedAt(new Date());
      bumpNoteEmails();
      return true;
    } catch (err) {
      setError(`${apiMessage(err, "שמירת הטיוטה נכשלה")} — התוכן לא נמחק, נסו שוב`);
      return false;
    } finally {
      setSavingDraft(false);
    }
  }

  async function send() {
    if (busy || uploading || sendingRef.current) return;
    if (block) {
      setMissingField(block.field);
      const target = { to: `note-email-to-${id}`, cc: `note-email-cc-${id}`, subject: `note-email-subject-${id}` }[block.field];
      if (target) setTimeout(() => document.getElementById(target)?.focus(), 0);
      return;
    }
    setMissingField(null);
    sendingRef.current = true;
    setSending(true);
    setError("");
    try {
      const { data } = await api.send(payload());
      clearTimeout(backupTimerRef.current);
      if (backupKey) removeDraft(backupKey);
      setDirty(false);
      setSent({ from: data.sender_email || senderEmail });
      bumpNoteEmails();
      setTimeout(() => closeNoteEmail(id), SENT_CLOSE_DELAY);
    } catch (err) {
      setError(apiMessage(err, "שליחת המייל נכשלה — התוכן לא נמחק, נסו שוב"));
      // A refused send (422) went back to being the server draft, with what was typed.
      if (err?.response?.status === 422) {
        const returnedDraft = err.response.data?.detail?.draft_id;
        if (isSchool && returnedDraft) setDraftId(returnedDraft);
        createdHereRef.current = false;
        addedKeysRef.current = [];
        setHasServerDraft(true);
        setDirty(false);
        if (backupKey) removeDraft(backupKey);
        bumpNoteEmails();
      }
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    setError("");
    let running = totalBytes;
    let count = attachments.length;
    for (const file of files) {
      const ext = file.name.includes(".") ? file.name.slice(file.name.lastIndexOf(".")).toLowerCase() : "";
      if (limits.extensions.length && !limits.extensions.includes(ext)) {
        setError(`לא ניתן לצרף את "${file.name}" — סוג קובץ זה אינו מותר`);
        continue;
      }
      if (count >= limits.max_attachments) {
        setError(`ניתן לצרף עד ${limits.max_attachments} קבצים`);
        break;
      }
      if (running + file.size > limits.max_attachments_bytes) {
        setError(`לא ניתן לצרף את "${file.name}" — הקבצים יחד גדולים מ-${mbLabel(limits.max_attachments_bytes)}. אפשר לשלוח קישור לקובץ במקום`);
        continue;
      }
      running += file.size;
      count += 1;
      setUploading(n => n + 1);
      try {
        const form = new FormData();
        form.append("file", file);
        const hadDraft = isSchool ? !!draftIdRef.current : hasServerDraft;
        const { data } = await api.upload(form);
        if (!hadDraft) createdHereRef.current = true;
        setHasServerDraft(true);
        addedKeysRef.current.push(data.attachment.key);
        setAttachments(prev => [...prev, data.attachment]);
        changed();
      } catch (err) {
        running -= file.size;
        count -= 1;
        setError(apiMessage(err, `העלאת "${file.name}" נכשלה`));
      } finally {
        setUploading(n => n - 1);
      }
    }
  }

  async function removeAttachment(a) {
    try {
      await api.removeAttachment(a.key);
      setAttachments(prev => prev.filter(x => x.key !== a.key));
      changed();
    } catch (err) {
      setError(apiMessage(err, "הסרת הקובץ נכשלה"));
    }
  }

  function requestClose() {
    if (dirty && !sent) setAsk("close");
    else closeNoteEmail(id);
  }

  async function discardAndClose() {
    setAsk(null);
    clearTimeout(backupTimerRef.current);
    if (backupKey) removeDraft(backupKey);
    if (createdHereRef.current) {
      try { await api.deleteDraft(); bumpNoteEmails(); } catch { /* the daily cleanup removes it */ }
    } else {
      for (const key of addedKeysRef.current) {
        try { await api.removeAttachment(key); } catch { /* stays on the draft */ }
      }
    }
    closeNoteEmail(id);
  }

  async function saveAndClose() {
    setAsk(null);
    if (await saveDraft()) closeNoteEmail(id);
  }

  async function deleteDraft() {
    setAsk(null);
    try {
      await api.deleteDraft();
      clearTimeout(backupTimerRef.current);
      if (backupKey) removeDraft(backupKey);
      bumpNoteEmails();
      closeNoteEmail(id);
    } catch (err) {
      setError(apiMessage(err, "מחיקת הטיוטה נכשלה"));
    }
  }

  function restartFromNote() {
    const fromNote = win.noteHtml || options?.note_html || plainTextToHtml(options?.note_text || "");
    const noteHtml = sigOn && options?.signature?.html ? withSignature(fromNote, options.signature.html) : fromNote;
    setHtml(noteHtml);
    setEditorInit({ key: Date.now(), html: noteHtml });
    setNotice(null);
    changed({ html: noteHtml });
  }

  function toggleSignature(on) {
    const sigHtml = options?.signature?.html;
    if (!editorRef.current || (on && !sigHtml)) return;
    if (on) addSignatureToEditor(editorRef.current, sigHtml);
    else removeSignatureFromEditor(editorRef.current);
    setSigOn(on);
  }

  // After "הגדרות המייל שלי": a new signature replaces the one in the body; a new subject template
  // replaces the subject only while the user hasn't changed it.
  function settingsSaved(data) {
    if (!options) return;
    const next = { ...options, signature: { ...(options.signature || {}), html: data.signature_html, auto: data.signature_auto } };
    if (!isSchool && options.subject_values) {
      const newSubject = renderSubject(data.subject_template, options.subject_values);
      if (subject === options.default_subject && newSubject !== subject) {
        setSubject(newSubject);
        changed({ subject: newSubject });
      }
      next.default_subject = newSubject;
      next.subject_template = data.subject_template;
    }
    setOptions(next);
    // Only a CHANGED signature touches the body — saving the subject (or "add automatically")
    // must never overwrite what the user edited in this email's signature.
    if ((data.signature_html || null) === (options.signature?.html || null)) return;
    if (sigOn) {
      if (data.signature_html) addSignatureToEditor(editorRef.current, data.signature_html);
      else { removeSignatureFromEditor(editorRef.current); setSigOn(false); }
    } else if (data.signature_html && !options.signature?.html) {
      // The first signature, set up from this window: the user expects to see it here.
      addSignatureToEditor(editorRef.current, data.signature_html);
      setSigOn(true);
    }
  }

  function loadTemplates() {
    setTemplatesError("");
    axios.get("/personal/email-templates").then(({ data }) => setTemplates(data.templates || []))
      .catch(err => setTemplatesError(apiMessage(err, "טעינת התבניות נכשלה")));
  }

  function openTemplates() {
    setTemplatesOpen(o => !o);
    if (!templates) loadTemplates();
  }

  // At the cursor (the editor keeps its last selection while the menu has focus).
  function insertTemplate(t) {
    setTemplatesOpen(false);
    editorRef.current?.chain().focus().insertContent(t.body_html).run();
  }

  function toggleContact(c) {
    if (!c.email || busy) return;
    const key = c.email.toLowerCase();
    const inTo = to.some(r => r.email.toLowerCase() === key);
    const inCc = cc.some(r => r.email.toLowerCase() === key);
    let nextTo = to, nextCc = cc;
    if (inTo || inCc) {
      nextTo = to.filter(r => r.email.toLowerCase() !== key);
      nextCc = cc.filter(r => r.email.toLowerCase() !== key);
    } else {
      nextTo = [...to, { email: c.email, name: c.name, label: c.label, kind: "contact" }];
    }
    setTo(nextTo);
    setCc(nextCc);
    changed({ to: nextTo, cc: nextCc });
  }

  // The editor takes whatever height the window leaves it, and follows the window as it's resized.
  useEffect(() => {
    const el = editorAreaRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setEditorHeight(Math.max(MIN_EDITOR_HEIGHT, el.clientHeight - 4)));
    ro.observe(el);
    return () => ro.disconnect();
  }, [options, minimized]);

  useEffect(() => () => stopPointer(), []); // eslint-disable-line react-hooks/exhaustive-deps

  function stopPointer() {
    dragRef.current = null;
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    document.removeEventListener("mousemove", onPointerMove);
    document.removeEventListener("mouseup", stopPointer);
  }

  function onPointerMove(e) {
    const d = dragRef.current;
    if (!d) return;
    const dx = e.clientX - d.startX;
    const dy = e.clientY - d.startY;
    if (d.dir === "move") {
      setRect(r => ({
        ...r,
        x: Math.min(Math.max(0, d.x + dx), window.innerWidth - 120),
        y: Math.min(Math.max(0, d.y + dy), window.innerHeight - 48),
      }));
      return;
    }
    const west = d.dir.includes("w");
    const north = d.dir.includes("n");
    let w = d.w;
    let h = d.h;
    if (d.dir.includes("e")) w = d.w + dx;
    if (west) w = d.w - dx;
    if (d.dir.includes("s")) h = d.h + dy;
    if (north) h = d.h - dy;
    const maxW = west ? d.x + d.w : window.innerWidth - d.x;
    const maxH = north ? d.y + d.h : window.innerHeight - d.y;
    w = Math.min(Math.max(MIN_WIDTH, w), Math.max(MIN_WIDTH, maxW));
    h = Math.min(Math.max(MIN_HEIGHT, h), Math.max(MIN_HEIGHT, maxH));
    setRect({ x: west ? d.x + d.w - w : d.x, y: north ? d.y + d.h - h : d.y, w, h });
  }

  function startPointer(e, dir, cursor) {
    if (e.button !== 0) return;
    if (dir === "move" && e.target.closest("button")) return;
    e.preventDefault();
    e.stopPropagation();
    if (dir !== "move") maximizedRef.current = null;
    dragRef.current = { dir, startX: e.clientX, startY: e.clientY, ...rect };
    document.body.style.cursor = cursor;
    document.body.style.userSelect = "none";
    document.addEventListener("mousemove", onPointerMove);
    document.addEventListener("mouseup", stopPointer);
  }

  function toggleMaximize() {
    if (maximizedRef.current) {
      setRect(maximizedRef.current);
      maximizedRef.current = null;
      return;
    }
    maximizedRef.current = rect;
    setRect({ x: MAXIMIZED_MARGIN, y: MAXIMIZED_MARGIN, w: window.innerWidth - MAXIMIZED_MARGIN * 2, h: window.innerHeight - MAXIMIZED_MARGIN * 2 });
  }

  const contacts = useMemo(() => options?.contacts || [], [options]);
  const users = useMemo(() => options?.users || [], [options]);
  const chosen = new Set([...to, ...cc].map(r => r.email.toLowerCase()));
  const title = subject.trim() || "מייל חדש";

  if (minimized) {
    return (
      <button type="button" dir="rtl" onClick={() => setEmailMinimized(id, false)} aria-label={`שחזור חלון המייל ${title}`}
        style={{ position: "fixed", left: 16 + slot * (PILL_WIDTH + GAP), bottom: 0, zIndex: 65, width: PILL_WIDTH }}
        className="rounded-t-xl bg-slate-800 text-white px-4 py-2.5 shadow-xl flex items-center gap-2 text-sm font-semibold hover:bg-slate-700">
        <span aria-hidden="true">✉</span>
        <span className="truncate flex-1 text-right">{title}</span>
        {dirty && <span className="w-2 h-2 rounded-full bg-amber-400 flex-shrink-0" title="יש שינויים שלא נשמרו" aria-label="יש שינויים שלא נשמרו" />}
      </button>
    );
  }

  const maximized = !!maximizedRef.current;
  const style = { position: "fixed", left: rect.x, top: rect.y, width: rect.w, height: rect.h, zIndex: 65 };

  return (
    <div role="region" aria-label={`מייל חדש: ${title}`} dir="rtl" style={style}
      className={`bg-white shadow-2xl border border-slate-300 flex flex-col overflow-hidden rounded-2xl ${dragOver ? "ring-4 ring-blue-300" : ""}`}
      onDragOver={e => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); setDragOver(true); } }}
      onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget)) setDragOver(false); }}
      onDrop={e => { e.preventDefault(); setDragOver(false); if (!busy) uploadFiles(e.dataTransfer.files); }}
      onKeyDown={e => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); send(); }
        else if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "s") { e.preventDefault(); saveDraft(); }
      }}>
      <div onMouseDown={e => startPointer(e, "move", "move")} onDoubleClick={e => { if (!e.target.closest("button")) toggleMaximize(); }}
        title="גרירה להזזה · לחיצה כפולה להגדלה / החזרה לגודל הקודם · אפשר לשנות גודל מכל קצה"
        className="flex items-center gap-2 bg-slate-800 text-white px-4 py-2.5 flex-shrink-0 cursor-move select-none">
        <span aria-hidden="true">✉</span>
        <h2 className="text-sm font-bold truncate flex-1">{title}</h2>
        <button type="button" onClick={() => setEmailMinimized(id, true)} aria-label="מזער את חלון המייל" title="מזער (אפשר להמשיך לעבור בין דפים)"
          className="text-slate-300 hover:text-white px-1">
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"><line x1="5" y1="19" x2="19" y2="19" /></svg>
        </button>
        <button type="button" onClick={toggleMaximize} aria-label={maximized ? "החזר את חלון המייל לגודל הקודם" : "הגדל את חלון המייל למסך מלא"}
          className="text-slate-300 hover:text-white px-1">
          <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
            {maximized
              ? <><polyline points="4 14 10 14 10 20" /><polyline points="20 10 14 10 14 4" /></>
              : <><polyline points="15 3 21 3 21 9" /><polyline points="9 21 3 21 3 15" /></>}
          </svg>
        </button>
        <button type="button" onClick={requestClose} aria-label="סגור את חלון המייל" className="text-slate-300 hover:text-white px-1">
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"><line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" /></svg>
        </button>
      </div>

      {loadError && <div role="alert" className="m-4 text-sm text-red-600">{loadError}</div>}
      {!options && !loadError && <div role="status" aria-label="טוען חלון מייל" className="p-6 text-center text-sm text-slate-400">טוען…</div>}

      {options && (
        <div className="flex-1 min-h-0 overflow-y-auto px-4 pt-1 pb-2 flex flex-col">
          {sent && (
            <div role="status" className="my-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm px-4 py-3 text-center">
              ✓ המייל נשלח מ-<span dir="ltr">{sent.from}</span>
            </div>
          )}
          {notice && !sent && (
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs bg-blue-50 border border-blue-200 text-blue-900 rounded-lg px-3 py-1.5">
              <span className="flex-1 min-w-0">{notice.text}</span>
              {notice.canRestart && (
                <button type="button" onClick={restartFromNote} className="underline font-semibold">התחל מחדש מתוכן ההערה</button>
              )}
              <button type="button" onClick={() => setNotice(null)} aria-label="סגור הודעה" className="text-blue-400 hover:text-blue-700">✕</button>
            </div>
          )}

          <div className="flex items-center gap-2 border-b border-slate-200 py-2 text-sm">
            <span className="text-xs text-slate-500 w-10 flex-shrink-0">מאת</span>
            {senderEmail
              ? <span className="text-slate-700 truncate">{options.sender.name} <span dir="ltr" className="text-slate-500">&lt;{senderEmail}&gt;</span></span>
              : <span role="alert" className="text-red-600 text-xs">לא נמצאה כתובת מייל למשתמש שלך — יש לעדכן אותה בפרופיל.</span>}
          </div>

          <RecipientChipsInput id={`note-email-to-${id}`} label="אל" value={to} contacts={contacts} users={users} disabled={busy}
            invalid={shownBlock?.field === "to"} errorText={shownBlock?.text}
            placeholder="הנמענים הראשיים — שם, תפקיד או כתובת מייל"
            onChange={v => { setTo(v); changed({ to: v }); }} />
          <RecipientChipsInput id={`note-email-cc-${id}`} label="עותק" value={cc} contacts={contacts} users={users} disabled={busy}
            invalid={shownBlock?.field === "cc"} errorText={shownBlock?.text}
            placeholder=""
            hint="מקבלים את המייל לידיעה בלבד (CC); כל הנמענים רואים אותם"
            onChange={v => { setCc(v); changed({ cc: v }); }} />

          {contacts.length > 0 && (
            <div className="py-2 border-b border-slate-200">
              <div className="text-[11px] text-slate-500 mb-1">אנשי הקשר של {schoolName || "בית הספר"} — לחיצה מוסיפה לשדה "אל":</div>
              <div className="flex flex-wrap gap-1.5">
                {contacts.map((c, i) => {
                  const on = c.email && chosen.has(c.email.toLowerCase());
                  return (
                    <button key={`${c.email || c.name}-${i}`} type="button" disabled={!c.email || busy}
                      aria-pressed={c.email ? !!on : undefined}
                      onClick={() => toggleContact(c)}
                      title={c.email ? c.email : "אין כתובת מייל לאיש קשר זה בטבלת אנשי הקשר — ניתן להוסיף בכרטיס בית הספר"}
                      className={`text-xs rounded-full px-2.5 py-1 border transition-colors ${!c.email
                        ? "border-dashed border-slate-300 text-slate-400 cursor-not-allowed"
                        : on ? "bg-blue-600 border-blue-600 text-white" : "bg-white border-slate-300 text-slate-700 hover:border-blue-400 hover:bg-blue-50"}`}>
                      {on && <span aria-hidden="true">✓ </span>}
                      {c.name} <span className={on ? "text-blue-100" : "text-slate-400"}>· {c.label}</span>
                      {c.participant && <span className={on ? "text-blue-100" : "text-emerald-600"}> · השתתף/ה בפגישה</span>}
                      {!c.email && <span> · אין מייל</span>}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className={`flex items-center gap-2 py-1.5 ${shownBlock?.field === "subject" ? "border border-red-400 bg-red-50/40 rounded-lg px-1.5 my-0.5" : "border-b border-slate-200"}`}>
            <label htmlFor={`note-email-subject-${id}`} className="text-xs text-slate-500 w-10 flex-shrink-0">נושא</label>
            <input id={`note-email-subject-${id}`} type="text" value={subject} disabled={busy} maxLength={250}
              placeholder={isSchool ? "נושא המייל" : undefined}
              aria-invalid={shownBlock?.field === "subject" || undefined}
              aria-describedby={shownBlock?.field === "subject" ? `note-email-subject-error-${id}` : undefined}
              onChange={e => { setSubject(e.target.value); changed({ subject: e.target.value }); }}
              className="flex-1 min-w-0 text-sm outline-none py-1 bg-transparent" />
            {!isSchool && (
              <button type="button" onClick={() => setSettingsDialog("subject")} disabled={busy}
                title="קביעת נוסח קבוע לנושא של כל מייל מהערת פגישה (שם המוסד, סמל, סוג הפגישה, תאריך…)"
                className="text-[11px] text-blue-600 hover:underline flex-shrink-0 disabled:opacity-50">
                התאמת נוסח
              </button>
            )}
          </div>
          {shownBlock?.field === "subject" && (
            <p id={`note-email-subject-error-${id}`} role="alert" className="text-[11px] text-red-600 mt-0.5">{shownBlock.text}</p>
          )}

          <div ref={editorAreaRef} className="pt-2 flex-1" style={{ minHeight: MIN_EDITOR_HEIGHT + 8 }}>
            <EditorBoundary message="טעינת עורך המייל נכשלה — רענון הדף יטען אותו מחדש (מה שהקלדת שמור בדפדפן)">
              <Suspense fallback={<div role="status" aria-label="טוען עורך" style={{ height: editorHeight }} className="rounded-lg border border-slate-200" />}>
                <RichNoteEditor
                  key={editorInit.key}
                  id={`note-email-body-${id}`}
                  ariaLabel="תוכן המייל"
                  value={editorInit.html}
                  extraExtensions={SIGNATURE_EXTENSIONS}
                  onReady={ed => { editorRef.current = ed; }}
                  onChange={({ html: h }) => { setHtml(h); setSigOn(hasSignatureBlock(h)); changed({ html: h }); }}
                  users={[]}
                  enableMentions={false}
                  contentClassName="rich-note-email"
                  height={editorHeight}
                  placeholder="תוכן המייל…"
                />
              </Suspense>
            </EditorBoundary>
          </div>

          {(attachments.length > 0 || uploading > 0) && (
            <div className="pt-2 flex flex-wrap items-center gap-1.5">
              {attachments.map(a => (
                <span key={a.key} className="inline-flex items-center gap-1.5 text-xs bg-slate-100 border border-slate-200 rounded-lg px-2 py-1">
                  <span aria-hidden="true">📎</span>
                  <span className="truncate max-w-[200px]">{a.filename}</span>
                  <span className="text-slate-400">{formatBytes(a.size || 0)}</span>
                  {!busy && <button type="button" aria-label={`הסר את הקובץ ${a.filename}`} onClick={() => removeAttachment(a)}
                    className="text-slate-400 hover:text-red-600">✕</button>}
                </span>
              ))}
              {uploading > 0 && <span role="status" className="text-xs text-slate-500">מעלה קובץ…</span>}
              <span className={`text-[11px] ${totalBytes > limits.max_attachments_bytes ? "text-red-600" : "text-slate-400"}`}>
                {formatBytes(totalBytes)} מתוך {mbLabel(limits.max_attachments_bytes)}
              </span>
            </div>
          )}

          {shownBlock?.field === "general" && (
            <div role="alert" className="mt-2 text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{shownBlock.text}</div>
          )}
          {error && <div role="alert" className="mt-2 text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>}
        </div>
      )}

      {options && (
        <div className="flex items-center gap-2 px-4 py-2.5 border-t border-slate-200 bg-slate-50 flex-shrink-0 flex-wrap">
          <button type="button" onClick={send} disabled={busy || uploading > 0} title={blockReason || "שליחה (Ctrl+Enter)"}
            className="btn-blue text-sm px-5 py-1.5 disabled:opacity-50">
            {sending ? "שולח…" : "שליחה"}
          </button>
          <button type="button" onClick={() => fileInputRef.current?.click()} disabled={busy} aria-label="צרף קובץ" title="צרף קובץ (אפשר גם לגרור לחלון)"
            className="text-slate-500 hover:text-slate-800 px-1.5 py-1 rounded-lg hover:bg-slate-200 disabled:opacity-40">
            <svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
            </svg>
          </button>
          <input ref={fileInputRef} type="file" multiple className="hidden" aria-label="בחירת קבצים לצירוף"
            accept={limits.extensions.join(",")}
            onChange={e => { uploadFiles(e.target.files); e.target.value = ""; }} />
          {options.signature?.html ? (
            <label className="flex items-center gap-1 text-xs text-slate-600 cursor-pointer" title="החתימה שלך בסוף המייל">
              <input type="checkbox" checked={sigOn} disabled={busy} onChange={e => toggleSignature(e.target.checked)} />
              חתימה
              <button type="button" onClick={() => setSettingsDialog("signature")} disabled={busy}
                aria-label="עריכת החתימה" title="עריכת החתימה" className="text-blue-600 hover:underline mr-0.5">✎</button>
            </label>
          ) : options.signature?.source === "app" ? (
            <button type="button" onClick={() => setSettingsDialog("signature")} disabled={busy}
              title="חתימה שתתווסף לכל מייל חדש — שומרים אותה פעם אחת"
              className="text-xs text-blue-600 hover:underline">
              + הגדרת חתימה
            </button>
          ) : null}
          <div className="relative">
            {/* Its mousedown never reaches the menu's "click outside" listener — otherwise a click
                here would close the open menu and the same click would open it again. */}
            <button type="button" onClick={openTemplates} disabled={busy} aria-expanded={templatesOpen} aria-haspopup="menu"
              onMouseDown={e => e.stopPropagation()}
              title="הכנסת טקסט שמור במקום הסמן"
              className="text-xs px-3 py-1.5 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 font-semibold disabled:opacity-50">
              תבניות ▾
            </button>
            {templatesOpen && (
              <TemplatesMenu templates={templates} error={templatesError}
                onPick={insertTemplate}
                onManage={() => { setTemplatesOpen(false); setSettingsDialog("templates"); }}
                onClose={() => setTemplatesOpen(false)} />
            )}
          </div>
          <button type="button" onClick={saveDraft} disabled={busy || !dirty}
            className="text-xs px-3 py-1.5 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 font-semibold disabled:opacity-50">
            {savingDraft ? "שומר…" : "שמירת טיוטה"}
          </button>
          <button type="button" onClick={requestClose} disabled={sending}
            className="text-xs px-3 py-1.5 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 font-semibold">
            ביטול
          </button>
          <div className="text-[11px] flex-1 min-w-0" aria-live="polite">
            {dirty ? <span className="text-amber-700">● יש שינויים שלא נשמרו</span>
              : savedAt ? <span className="text-emerald-700">✓ הטיוטה נשמרה ב-{formatTime(savedAt)}</span> : null}
          </div>
          {hasServerDraft && !sent && (
            <button type="button" onClick={() => setAsk("delete")} disabled={busy} aria-label="מחק את הטיוטה" title="מחק את הטיוטה"
              className="text-slate-400 hover:text-red-600 px-1">
              <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6M14 11v6" /><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
              </svg>
            </button>
          )}
        </div>
      )}

      {RESIZE_GRIPS.map(grip => (
        <div key={grip.dir} aria-hidden="true" onMouseDown={e => startPointer(e, grip.dir, grip.cursor)}
          style={{ position: "absolute", zIndex: grip.dir.length === 2 ? 3 : 2, cursor: grip.cursor, touchAction: "none", ...grip.style }} />
      ))}

      {ask === "close" && (
        <ConfirmDialog title="לשמור את המייל כטיוטה?" text="במייל יש שינויים שעדיין לא נשמרו. אם לא תשמור — הם יימחקו."
          buttons={[
            { label: "שמור כטיוטה", onClick: saveAndClose, primary: true },
            { label: "אל תשמור", onClick: discardAndClose, danger: true },
            { label: "חזרה למייל", onClick: () => setAsk(null) },
          ]} onCancel={() => setAsk(null)} />
      )}
      {settingsDialog && (
        <EmailSettingsDialog section={settingsDialog} subjectValues={isSchool ? null : options?.subject_values}
          onClose={() => setSettingsDialog(null)} onSaved={settingsSaved} onTemplatesChanged={() => setTemplates(null)} />
      )}
      {ask === "delete" && (
        <ConfirmDialog title="למחוק את הטיוטה?" text="הטיוטה והקבצים שצורפו אליה יימחקו."
          buttons={[
            { label: "לא", onClick: () => setAsk(null) },
            { label: "כן, למחוק", onClick: deleteDraft, danger: true },
          ]} onCancel={() => setAsk(null)} />
      )}
    </div>
  );
}

// "תבניות ▾": the user's templates (inserted at the cursor) — hovering one shows its full text
// beside the menu — and "ניהול תבניות" (written / edited / deleted there).
function TemplatesMenu({ templates, error, onPick, onManage, onClose }) {
  const ref = useRef(null);
  const [preview, setPreview] = useState(null);
  useEffect(() => {
    function onDown(e) { if (ref.current && !ref.current.contains(e.target)) onClose(); }
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [onClose]);
  return (
    <div ref={ref} dir="rtl" className="absolute bottom-full mb-1 right-0 z-20"
      onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}>
      <div className="w-80 bg-white border border-slate-200 rounded-xl shadow-xl overflow-hidden">
      {/* Above the list: the menu grows upward, so the rows never move under the mouse. */}
      {preview && (
        <div id="email-template-preview" role="tooltip" className="max-h-40 overflow-y-auto bg-slate-50 border-b border-slate-200 p-3">
          <div className="text-[11px] text-slate-400 mb-1">{preview.name}</div>
          <RichNoteView html={preview.body_html} className="rich-note-email" />
        </div>
      )}
      <div role="menu" aria-label="תבניות טקסט">
        {error && <div role="alert" className="px-3 py-2 text-xs text-red-600">{error}</div>}
        {!templates && !error && <div role="status" aria-label="טוען תבניות" className="px-3 py-2 text-xs text-slate-400">טוען…</div>}
        {templates && templates.length === 0 && (
          <div className="px-3 py-2 text-xs text-slate-500">עדיין אין תבניות — אפשר להוסיף ב"ניהול תבניות".</div>
        )}
        {templates?.length > 0 && (
          <div className="divide-y divide-slate-100 max-h-56 overflow-y-auto">
            {templates.map(t => (
              <button key={t.id} type="button" role="menuitem" onMouseDown={e => e.preventDefault()} onClick={() => onPick(t)}
                onMouseEnter={() => setPreview(t)} onMouseLeave={() => setPreview(p => (p?.id === t.id ? null : p))}
                onFocus={() => setPreview(t)} onBlur={() => setPreview(p => (p?.id === t.id ? null : p))}
                aria-describedby={preview?.id === t.id ? "email-template-preview" : undefined}
                className="w-full text-right px-3 py-2 text-sm text-slate-700 hover:bg-blue-50 focus:bg-blue-50 outline-none truncate">
                {t.name}
              </button>
            ))}
          </div>
        )}
        <div className="border-t border-slate-200 px-3 py-2">
          <button type="button" role="menuitem" onClick={onManage}
            className="inline-flex items-center gap-1.5 text-xs font-semibold text-blue-600 hover:text-blue-800 underline underline-offset-2">
            <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
            </svg>
            ניהול תבניות
          </button>
        </div>
      </div>
      </div>
    </div>
  );
}

function ConfirmDialog({ title, text, buttons, onCancel }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="note-email-confirm-title" aria-describedby="note-email-confirm-desc"
        onKeyDown={handleKeyDown} className="glass-card rounded-2xl p-6 w-[380px] max-w-[calc(100vw-32px)] flex flex-col gap-4">
        <h2 id="note-email-confirm-title" className="text-base font-bold text-slate-800 text-center">{title}</h2>
        <p id="note-email-confirm-desc" className="text-sm text-slate-600 text-center leading-relaxed">{text}</p>
        <div className="flex gap-2 justify-center flex-wrap">
          {buttons.map(b => (
            <button key={b.label} type="button" onClick={b.onClick}
              className={b.primary ? "btn-blue text-sm px-5 py-2"
                : b.danger ? "px-4 py-2 rounded-full border border-red-300 hover:bg-red-50 text-red-600 text-sm font-semibold"
                : "px-4 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold"}>
              {b.label}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

// "✉ נשלח ל…" under a note → what was actually sent.
export function SentNoteEmailDialog({ schoolId, meetingId, emailId, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    // No meeting: "הצג את המייל" from the card's תיעוד פעולות (any email of the card).
    axios.get(meetingId ? `/schools/${schoolId}/meetings/${meetingId}/note-emails/${emailId}` : `/schools/${schoolId}/emails/${emailId}`)
      .then(({ data: d }) => setData(d)).catch(e => setErr(apiMessage(e, "טעינת המייל נכשלה")));
  }, [schoolId, meetingId, emailId]);
  const list = rs => (rs || []).map(r => `${chipText(r)}${r.kind === "contact" || r.kind === "user" ? ` <${r.email}>` : ""}`).join(", ");
  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="sent-note-email-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-5 w-[640px] max-w-[calc(100vw-32px)] max-h-[85vh] flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h2 id="sent-note-email-title" className="text-base font-bold text-slate-800 flex-1">המייל שנשלח</h2>
          <button type="button" onClick={onClose} aria-label="סגור" className="text-slate-400 hover:text-slate-700">✕</button>
        </div>
        {err && <div role="alert" className="text-sm text-red-600">{err}</div>}
        {!data && !err && <div role="status" aria-label="טוען" className="text-sm text-slate-400">טוען…</div>}
        {data && (
          <>
            <dl className="text-xs text-slate-600 grid gap-1" style={{ gridTemplateColumns: "56px 1fr" }}>
              <dt className="text-slate-400">מאת</dt><dd>{data.sender_name} <span dir="ltr">&lt;{data.sender_email}&gt;</span></dd>
              <dt className="text-slate-400">אל</dt><dd>{list(data.to)}</dd>
              {data.cc?.length > 0 && <><dt className="text-slate-400">עותק</dt><dd>{list(data.cc)}</dd></>}
              <dt className="text-slate-400">נושא</dt><dd className="font-semibold text-slate-800">{data.subject}</dd>
              <dt className="text-slate-400">נשלח</dt><dd>{new Date(data.sent_at).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" })}</dd>
              {data.attachments?.length > 0 && <><dt className="text-slate-400">קבצים</dt><dd>📎 {data.attachments.join(", ")}</dd></>}
            </dl>
            {data.bounced && (
              <div role="alert" className="text-xs text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                ⚠ המייל לא נמסר לאחד הנמענים או יותר — כדאי לבדוק את כתובות המייל.
              </div>
            )}
            <div className="flex-1 min-h-0 overflow-y-auto border border-slate-200 rounded-xl p-3 bg-white">
              <SentBody html={data.body_html} />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function SentBody({ html }) {
  return <RichNoteView html={html} text="" className="rich-note-email" />;
}
