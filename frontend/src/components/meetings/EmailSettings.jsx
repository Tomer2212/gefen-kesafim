import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { RichNoteView } from "./RichNoteView";
import { EditorBoundary } from "./noteDialogs";
import {
  DEFAULT_SUBJECT_TEMPLATE, SAMPLE_SUBJECT_VALUES, SUBJECT_TAGS, displayToTemplate, renderSubject, templateToDisplay,
} from "../../constants/emailSubject";

// The user's own email settings — "נושא המייל" (a template of text + tags), "חתימה" (Microsoft has
// no API for Outlook signatures, so it is kept here) and "תבניות טקסט" (inserted into a body).
// Server: /personal/email-settings + /personal/email-templates (the caller's own only).
// Shown in אזור אישי → "מייל" and as a window from the email composer (EmailSettingsDialog).

const RichNoteEditor = lazy(() => import("./RichNoteEditor").then(m => ({ default: m.RichNoteEditor })));

function apiMessage(err, fallback) {
  const d = err?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return fallback;
}

const isEmptyHtml = html => !String(html || "").replace(/<[^>]*>|&nbsp;|\s/g, "");

export const EMAIL_SETTINGS_SECTIONS = [
  { id: "subject", label: "נושא המייל" },
  { id: "signature", label: "חתימה" },
  { id: "templates", label: "תבניות טקסט" },
];

// `subjectValues`: the open email's real values, so the preview shows its own subject.
// `onSaved(settings)`: after a subject / signature save; `onTemplatesChanged()`: after a template change.
// `onDirtyChange(bool)`: whether any section has unsaved edits (the dialog asks before closing).
export function EmailSettingsPanel({ section, onSectionChange, subjectValues, onSaved, onTemplatesChanged, onDirtyChange }) {
  const [settings, setSettings] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [inner, setInner] = useState(section || "subject");
  const current = section || inner;
  const setCurrent = id => (onSectionChange ? onSectionChange(id) : setInner(id));
  const [dirtyMap, setDirtyMap] = useState({});
  const markDirty = useCallback((key, value) => {
    setDirtyMap(prev => (!!prev[key] === !!value ? prev : { ...prev, [key]: !!value }));
  }, []);
  const anyDirty = Object.values(dirtyMap).some(Boolean);
  useEffect(() => { onDirtyChange?.(anyDirty); }, [anyDirty, onDirtyChange]);

  useEffect(() => {
    axios.get("/personal/email-settings").then(({ data }) => setSettings(data))
      .catch(err => setLoadError(apiMessage(err, "טעינת הגדרות המייל נכשלה")));
  }, []);

  function saved(data) {
    setSettings(data);
    onSaved?.(data);
  }

  return (
    <div dir="rtl" className="flex flex-col gap-3">
      <div role="tablist" aria-label="הגדרות מייל" className="flex gap-1.5 flex-wrap">
        {EMAIL_SETTINGS_SECTIONS.map(s => (
          <button key={s.id} type="button" role="tab" aria-selected={current === s.id} onClick={() => setCurrent(s.id)}
            title={dirtyMap[s.id] ? "יש כאן שינויים שלא נשמרו" : undefined}
            className={`text-sm px-3.5 py-1.5 rounded-full border font-semibold ${current === s.id
              ? "bg-blue-600 border-blue-600 text-white" : "bg-white border-slate-300 text-slate-600 hover:border-blue-400"}`}>
            {s.label}{dirtyMap[s.id] && <span aria-label="(לא נשמר)" className="text-amber-400"> ●</span>}
          </button>
        ))}
      </div>
      {loadError && <div role="alert" className="text-sm text-red-600">{loadError}</div>}
      {!settings && !loadError && <div role="status" aria-label="טוען" className="text-sm text-slate-400">טוען…</div>}
      {settings && (
        <div hidden={current !== "subject"}>
          <SubjectSection settings={settings} values={subjectValues} onSaved={saved} onDirty={v => markDirty("subject", v)} />
        </div>
      )}
      {settings && (
        <div hidden={current !== "signature"}>
          <SignatureSection settings={settings} onSaved={saved} onDirty={v => markDirty("signature", v)} />
        </div>
      )}
      <div hidden={current !== "templates"}>
        <TemplatesSection onChanged={onTemplatesChanged} onDirty={v => markDirty("templates", v)} />
      </div>
    </div>
  );
}

function SaveRow({ saving, dirty, onSave, savedMsg, error, extra = null }) {
  return (
    <div className="flex items-center gap-2 flex-wrap">
      <button type="button" onClick={onSave} disabled={saving || !dirty} className="btn-blue text-sm px-5 py-1.5 disabled:opacity-50">
        {saving ? "שומר…" : "שמירה"}
      </button>
      {extra}
      <span className="text-xs" aria-live="polite">
        {error ? <span role="alert" className="text-red-600">{error}</span>
          : dirty ? <span className="text-amber-700">● יש שינויים שלא נשמרו</span>
          : savedMsg ? <span className="text-emerald-700">✓ {savedMsg}</span> : null}
      </span>
    </div>
  );
}

function SubjectSection({ settings, values, onSaved, onDirty }) {
  const initial = templateToDisplay(settings.subject_template || DEFAULT_SUBJECT_TEMPLATE);
  const [text, setText] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [savedMsg, setSavedMsg] = useState("");
  const inputRef = useRef(null);
  const template = displayToTemplate(text);
  const dirty = template !== (settings.subject_template || DEFAULT_SUBJECT_TEMPLATE);
  const isDefault = template === DEFAULT_SUBJECT_TEMPLATE;
  useEffect(() => { onDirty(dirty); }, [dirty]); // eslint-disable-line react-hooks/exhaustive-deps
  const preview = renderSubject(template, values || SAMPLE_SUBJECT_VALUES);

  function insertTag(t) {
    const el = inputRef.current;
    const token = `{${t.label}}`;
    const start = el?.selectionStart ?? text.length;
    const end = el?.selectionEnd ?? text.length;
    const before = text.slice(0, start);
    const after = text.slice(end);
    const pad = before && !/\s$/.test(before) ? " " : "";
    const next = `${before}${pad}${token}${after && !/^\s/.test(after) ? " " : ""}${after}`;
    setText(next);
    setSavedMsg("");
    requestAnimationFrame(() => {
      const pos = (before + pad + token).length + 1;
      el?.focus();
      el?.setSelectionRange(pos, pos);
    });
  }

  async function save(nextTemplate = template) {
    setSaving(true);
    setError("");
    try {
      const { data } = await axios.put("/personal/email-settings", { subject_template: nextTemplate });
      setText(templateToDisplay(data.subject_template || DEFAULT_SUBJECT_TEMPLATE));
      setSavedMsg("נוסח הנושא נשמר — ישמש בכל מייל חדש מהערת פגישה");
      onSaved(data);
    } catch (err) {
      setError(apiMessage(err, "השמירה נכשלה — נסו שוב"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="email-subject-heading" className="flex flex-col gap-2.5">
      <h3 id="email-subject-heading" className="text-sm font-bold text-slate-800">נוסח הנושא של מייל מהערת פגישה</h3>
      <label htmlFor="email-subject-template" className="sr-only">נוסח הנושא</label>
      <input id="email-subject-template" ref={inputRef} type="text" value={text} maxLength={250}
        onChange={e => { setText(e.target.value); setSavedMsg(""); }}
        className="w-full text-sm bg-white border border-slate-800 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-blue-300" />
      <div>
        <div className="text-[11px] text-slate-500 mb-1">לחיצה על תגית מכניסה אותה במקום הסמן:</div>
        <div className="flex flex-wrap gap-1.5">
          {SUBJECT_TAGS.map(t => (
            <button key={t.key} type="button" onClick={() => insertTag(t)}
              className="text-xs px-2.5 py-1 rounded-full bg-blue-50 text-blue-700 border border-blue-200 hover:bg-blue-100">
              + {t.label}
            </button>
          ))}
        </div>
      </div>
      <div className="text-xs bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
        <span className="text-slate-500">{values ? "כך ייראה הנושא במייל הזה: " : "לדוגמה: "}</span>
        <span className="font-semibold text-slate-800">{preview || "—"}</span>
      </div>
      <SaveRow saving={saving} dirty={dirty} onSave={() => save()} savedMsg={savedMsg} error={error}
        extra={!isDefault || settings.subject_template ? (
          <button type="button" disabled={saving}
            onClick={() => { setText(templateToDisplay(DEFAULT_SUBJECT_TEMPLATE)); save(null); }}
            className="text-xs px-3 py-1.5 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 font-semibold">
            חזרה לנוסח ברירת המחדל
          </button>
        ) : null} />
    </section>
  );
}

function SignatureSection({ settings, onSaved, onDirty }) {
  const [html, setHtml] = useState(settings.signature_html || "");
  const [savedHtml, setSavedHtml] = useState(settings.signature_html || "");
  const [auto, setAuto] = useState(settings.signature_auto !== false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [savedMsg, setSavedMsg] = useState("");
  const dirty = (isEmptyHtml(html) ? "" : html) !== (isEmptyHtml(savedHtml) ? "" : savedHtml) || auto !== (settings.signature_auto !== false);
  useEffect(() => { onDirty(dirty); }, [dirty]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save() {
    setSaving(true);
    setError("");
    try {
      const { data } = await axios.put("/personal/email-settings", { signature_html: isEmptyHtml(html) ? null : html, signature_auto: auto });
      setSavedHtml(isEmptyHtml(html) ? "" : html);
      setSavedMsg(data.signature_html ? "החתימה נשמרה" : "החתימה הוסרה");
      onSaved(data);
    } catch (err) {
      setError(apiMessage(err, "השמירה נכשלה — נסו שוב"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="email-signature-heading" className="flex flex-col gap-2.5">
      <h3 id="email-signature-heading" className="text-sm font-bold text-slate-800">החתימה שלי</h3>
      <EditorBoundary message="טעינת העורך נכשלה — רענון הדף יטען אותו מחדש">
        <Suspense fallback={<div role="status" aria-label="טוען עורך" style={{ height: 160 }} className="rounded-lg border border-slate-200" />}>
          <RichNoteEditor id="email-signature-editor" ariaLabel="החתימה שלי" value={settings.signature_html || ""}
            onChange={({ html: h }) => { setHtml(h); setSavedMsg(""); }} users={[]} enableMentions={false}
            contentClassName="rich-note-email" height={160} placeholder="למשל: ישראל ישראלי · יועץ תקציבי · 050-0000000" />
        </Suspense>
      </EditorBoundary>
      <label className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer">
        <input type="checkbox" checked={auto} onChange={e => { setAuto(e.target.checked); setSavedMsg(""); }} />
        להוסיף את החתימה אוטומטית לכל מייל חדש
      </label>
      <SaveRow saving={saving} dirty={dirty} onSave={save} savedMsg={savedMsg} error={error} />
    </section>
  );
}

function TemplatesSection({ onChanged, onDirty }) {
  const [list, setList] = useState(null);
  const [limit, setLimit] = useState(50);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(null); // { id|null, name, html }
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [editorDirty, setEditorDirty] = useState(false);
  useEffect(() => { onDirty(!!editing && editorDirty); }, [editing, editorDirty]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!editing) setEditorDirty(false); }, [editing]);

  function load() {
    axios.get("/personal/email-templates").then(({ data }) => { setList(data.templates || []); setLimit(data.limit || 50); })
      .catch(err => setError(apiMessage(err, "טעינת התבניות נכשלה")));
  }
  useEffect(load, []);

  async function remove(t) {
    setConfirmDelete(null);
    try {
      await axios.delete(`/personal/email-templates/${t.id}`);
      setList(prev => prev.filter(x => x.id !== t.id));
      onChanged?.();
    } catch (err) {
      setError(apiMessage(err, "מחיקת התבנית נכשלה"));
    }
  }

  return (
    <section aria-labelledby="email-templates-heading" className="flex flex-col gap-2.5">
      <h3 id="email-templates-heading" className="text-sm font-bold text-slate-800">התבניות שלי</h3>
      <p className="text-xs text-slate-500 leading-relaxed">
        טקסטים שכותבים הרבה (פתיחה, סיום, הסבר קבוע). בחלון המייל, הכפתור "תבניות" מכניס תבנית במקום שבו עומד הסמן.
        התבניות שלך בלבד — אף אחד אחר לא רואה אותן.
      </p>
      {error && <div role="alert" className="text-xs text-red-600">{error}</div>}
      {!list && !error && <div role="status" aria-label="טוען תבניות" className="text-sm text-slate-400">טוען…</div>}
      {list && list.length === 0 && !editing && <div className="text-sm text-slate-400">עדיין אין תבניות.</div>}
      {list && list.map(t => (editing?.id === t.id ? (
        <TemplateEditor key={t.id} initial={editing} onCancel={() => setEditing(null)} onDirty={setEditorDirty}
          onSaved={row => { setList(prev => prev.map(x => (x.id === row.id ? row : x))); setEditing(null); onChanged?.(); }} />
      ) : (
        <div key={t.id} className="border border-slate-200 rounded-xl p-3 bg-white">
          <div className="flex items-center gap-2">
            <span className="font-semibold text-sm text-slate-800 flex-1 truncate">{t.name}</span>
            <button type="button" onClick={() => setEditing({ id: t.id, name: t.name, html: t.body_html })}
              className="text-xs text-blue-600 hover:underline">עריכה</button>
            <button type="button" onClick={() => setConfirmDelete(t)} aria-label={`מחק את התבנית ${t.name}`}
              className="text-xs text-red-600 hover:underline">מחיקה</button>
          </div>
          <div className="mt-1.5 max-h-24 overflow-hidden text-slate-600">
            <RichNoteView html={t.body_html} className="rich-note-email" />
          </div>
        </div>
      )))}
      {editing && !editing.id && (
        <TemplateEditor initial={editing} onCancel={() => setEditing(null)} onDirty={setEditorDirty}
          onSaved={row => { setList(prev => [...(prev || []), row]); setEditing(null); onChanged?.(); }} />
      )}
      {list && !editing && (
        <div>
          <button type="button" disabled={list.length >= limit} onClick={() => setEditing({ id: null, name: "", html: "" })}
            className="text-sm px-4 py-1.5 rounded-full border border-blue-300 text-blue-700 font-semibold hover:bg-blue-50 disabled:opacity-50">
            + תבנית חדשה
          </button>
          {list.length >= limit && <span className="text-xs text-slate-500 mr-2">הגעת למקסימום של {limit} תבניות</span>}
        </div>
      )}
      {confirmDelete && (
        <ConfirmDelete name={confirmDelete.name} onCancel={() => setConfirmDelete(null)} onConfirm={() => remove(confirmDelete)} />
      )}
    </section>
  );
}

function TemplateEditor({ initial, onCancel, onSaved, onDirty }) {
  const [name, setName] = useState(initial.name || "");
  const [html, setHtml] = useState(initial.html || "");
  const [touched, setTouched] = useState(false);
  useEffect(() => { onDirty?.(touched && (name.trim() || !isEmptyHtml(html))); }, [touched, name, html]); // eslint-disable-line react-hooks/exhaustive-deps
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const idBase = initial.id || "new";

  async function save() {
    if (!name.trim()) { setError("יש לתת שם לתבנית"); return; }
    if (isEmptyHtml(html)) { setError("התבנית ריקה"); return; }
    setSaving(true);
    setError("");
    try {
      const body = { name: name.trim(), body_html: html };
      const { data } = initial.id
        ? await axios.put(`/personal/email-templates/${initial.id}`, body)
        : await axios.post("/personal/email-templates", body);
      onSaved(data.template);
    } catch (err) {
      setError(apiMessage(err, "שמירת התבנית נכשלה — נסו שוב"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-blue-200 bg-blue-50/30 rounded-xl p-3 flex flex-col gap-2">
      <label htmlFor={`email-template-name-${idBase}`} className="text-xs font-semibold text-slate-600">שם התבנית</label>
      <input id={`email-template-name-${idBase}`} type="text" value={name} maxLength={80} autoFocus
        onChange={e => { setName(e.target.value); setTouched(true); }} placeholder="למשל: סיום מייל"
        className="w-full text-sm border border-slate-300 rounded-lg px-3 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-blue-300" />
      <EditorBoundary message="טעינת העורך נכשלה — רענון הדף יטען אותו מחדש">
        <Suspense fallback={<div role="status" aria-label="טוען עורך" style={{ height: 150 }} className="rounded-lg border border-slate-200" />}>
          <RichNoteEditor id={`email-template-editor-${idBase}`} ariaLabel="תוכן התבנית" value={initial.html || ""}
            onChange={({ html: h }) => { setHtml(h); setTouched(true); }} users={[]} enableMentions={false}
            contentClassName="rich-note-email" height={150} placeholder="תוכן התבנית…" />
        </Suspense>
      </EditorBoundary>
      {error && <div role="alert" className="text-xs text-red-600">{error}</div>}
      <div className="flex gap-2">
        <button type="button" onClick={save} disabled={saving} className="btn-blue text-sm px-5 py-1.5 disabled:opacity-50">
          {saving ? "שומר…" : "שמירת התבנית"}
        </button>
        <button type="button" onClick={onCancel} disabled={saving}
          className="text-sm px-4 py-1.5 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 font-semibold">
          ביטול
        </button>
      </div>
    </div>
  );
}

// Every delete asks first; focus starts on "לא", so Enter / Esc / a backdrop click keep it. Portaled:
// it may open inside the composer or a glass-card, and stops keydown so Esc never closes the outer window.
function ConfirmDelete({ name, onCancel, onConfirm }) {
  const { ref, handleKeyDown } = useFocusTrap(onCancel);
  return createPortal(
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 80 }} dir="rtl"
      onKeyDown={e => e.stopPropagation()} onClick={e => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="email-template-delete-title" aria-describedby="email-template-delete-desc"
        onKeyDown={handleKeyDown} className="glass-card rounded-2xl p-6 w-[380px] max-w-[calc(100vw-32px)] flex flex-col gap-4">
        <h2 id="email-template-delete-title" className="text-base font-bold text-slate-800 text-center">למחוק את התבנית?</h2>
        <p id="email-template-delete-desc" className="text-sm text-slate-600 text-center">התבנית "{name}" תימחק באופן סופי.</p>
        <div className="flex gap-3 justify-center">
          <button type="button" onClick={onCancel}
            className="px-6 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold">לא</button>
          <button type="button" onClick={onConfirm}
            className="px-6 py-2 rounded-full bg-red-600 hover:bg-red-700 text-white text-sm font-semibold">כן, למחוק</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function DiscardChanges({ onKeep, onDiscard }) {
  const { ref, handleKeyDown } = useFocusTrap(onKeep);
  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30" style={{ zIndex: 80 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget) onKeep(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="email-settings-discard-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-6 w-[380px] max-w-[calc(100vw-32px)] flex flex-col gap-4">
        <h2 id="email-settings-discard-title" className="text-base font-bold text-slate-800 text-center">יש שינויים שלא נשמרו</h2>
        <p className="text-sm text-slate-600 text-center">אם תסגור עכשיו, מה שלא נשמר יימחק.</p>
        <div className="flex gap-3 justify-center">
          <button type="button" onClick={onKeep} className="btn-blue text-sm px-5 py-2">חזרה לשמירה</button>
          <button type="button" onClick={onDiscard}
            className="px-4 py-2 rounded-full border border-red-300 hover:bg-red-50 text-red-600 text-sm font-semibold">סגירה בלי לשמור</button>
        </div>
      </div>
    </div>
  );
}

// From the email window ("התאמת נוסח", "עריכת חתימה", "ניהול תבניות").
export function EmailSettingsDialog({ section, subjectValues, onClose, onSaved, onTemplatesChanged }) {
  const [dirty, setDirty] = useState(false);
  const [askClose, setAskClose] = useState(false);
  const requestClose = () => (dirty ? setAskClose(true) : onClose());
  const { ref, handleKeyDown } = useFocusTrap(requestClose);
  const [current, setCurrent] = useState(section || "subject");
  return createPortal(
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onKeyDown={e => e.stopPropagation()} onClick={e => { if (e.target === e.currentTarget) requestClose(); }}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="email-settings-title" onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-5 w-[640px] max-w-[calc(100vw-32px)] max-h-[88vh] overflow-y-auto flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h2 id="email-settings-title" className="text-base font-bold text-slate-800 flex-1">הגדרות המייל שלי</h2>
          <button type="button" onClick={requestClose} aria-label="סגור" className="text-slate-400 hover:text-slate-700">✕</button>
        </div>
        <EmailSettingsPanel section={current} onSectionChange={setCurrent} subjectValues={subjectValues}
          onSaved={onSaved} onTemplatesChanged={onTemplatesChanged} onDirtyChange={setDirty} />
      </div>
      {askClose && <DiscardChanges onKeep={() => setAskClose(false)} onDiscard={onClose} />}
    </div>,
    document.body,
  );
}
