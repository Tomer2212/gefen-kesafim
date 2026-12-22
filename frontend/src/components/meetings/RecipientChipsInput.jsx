import { useMemo, useRef, useState } from "react";

// The "אל" / "עותק" field of the meeting-note email (NoteEmailComposer) — like Gmail: each
// recipient is a chip; typing suggests the school's contacts (by name or role) and the org's
// users (by name), and any email address can be typed or pasted (several at once, separated by
// commas / semicolons / spaces). A contact with no email is suggested but can't be picked.
// Recipient = { email, name, label, kind: "contact" | "user" | "free" }.

const EMAIL_RE = /^[^@\s<>"',;]+@[^@\s<>"',;]+\.[A-Za-z]{2,}$/; // mirrors note_emails.valid_email
// Addresses inside pasted text such as "רינה כהן <rina@school.org.il>; dan@x.co" (Outlook / Gmail).
const EMAIL_IN_TEXT_RE = /[^@\s<>"',;()[\]]+@[^@\s<>"',;()[\]]+\.[A-Za-z]{2,}/g;
const MAX_SUGGESTIONS = 8;

export function isValidEmail(value) {
  return EMAIL_RE.test((value || "").trim());
}

// A typed address that belongs to a known contact / user shows their name and role.
export function recipientFromEmail(email, contacts, users) {
  const key = email.trim().toLowerCase();
  const c = contacts.find(x => x.email && x.email.toLowerCase() === key);
  if (c) return { email: c.email, name: c.name, label: c.label, kind: "contact" };
  const u = users.find(x => x.email && x.email.toLowerCase() === key);
  if (u) return { email: u.email, name: u.name, label: "משתמש/ת בארגון", kind: "user" };
  return { email: email.trim(), name: null, label: null, kind: "free" };
}

export function chipText(r) {
  if (r.kind === "contact" && r.name) return `${r.name}${r.label ? ` (${r.label})` : ""}`;
  return r.name || r.email;
}

// `invalid` + `errorText`: set by the window after a send attempt that this field blocked (no
// recipient / a bad address) — a red frame and the reason under the field.
export default function RecipientChipsInput({ id, label, value, onChange, contacts, users, disabled, autoFocus, trailing, placeholder, hint, invalid, errorText }) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef(null);
  const listId = `${id}-suggestions`;
  const taken = useMemo(() => new Set(value.map(r => r.email.toLowerCase())), [value]);

  const suggestions = useMemo(() => {
    const q = text.trim().toLowerCase();
    if (!q) return [];
    const out = [];
    if (isValidEmail(q) && !taken.has(q)
        && !contacts.some(c => c.email?.toLowerCase() === q) && !users.some(u => u.email?.toLowerCase() === q)) {
      out.push({ type: "free", email: text.trim() });
    }
    for (const c of contacts) {
      if ([c.name, c.label, c.email].some(v => (v || "").toLowerCase().includes(q)) && !(c.email && taken.has(c.email.toLowerCase()))) {
        out.push({ type: "contact", ...c });
      }
    }
    for (const u of users) {
      if ([u.name, u.email].some(v => (v || "").toLowerCase().includes(q)) && !(u.email && taken.has(u.email.toLowerCase()))) {
        out.push({ type: "user", ...u });
      }
    }
    return out.slice(0, MAX_SUGGESTIONS);
  }, [text, contacts, users, taken]);

  function add(recipients) {
    const next = [...value];
    const seen = new Set(next.map(r => r.email.toLowerCase()));
    for (const r of recipients) {
      const key = r.email.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      next.push(r);
    }
    onChange(next);
  }

  // Free text → chips: every piece becomes a recipient (an invalid one shows red).
  function commitText(raw = text) {
    const parts = raw.split(/[,;\s]+/).map(p => p.trim()).filter(Boolean);
    if (!parts.length) return;
    add(parts.map(p => recipientFromEmail(p, contacts, users)));
    setText("");
    setOpen(false);
  }

  function pick(s) {
    if (!s || (s.type === "contact" && !s.email) || (s.type === "user" && !s.email)) return;
    if (s.type === "free") add([recipientFromEmail(s.email, contacts, users)]);
    else if (s.type === "contact") add([{ email: s.email, name: s.name, label: s.label, kind: "contact" }]);
    else add([{ email: s.email, name: s.name, label: "משתמש/ת בארגון", kind: "user" }]);
    setText("");
    setOpen(false);
    inputRef.current?.focus();
  }

  function onKeyDown(e) {
    // Ctrl+Enter (send) with an address still being typed: it becomes a chip first and the send
    // waits for the next Ctrl+Enter — otherwise the email would go out without it.
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && text.trim()) {
      e.preventDefault();
      e.stopPropagation();
      commitText();
      return;
    }
    if (e.key === "ArrowDown" && suggestions.length) {
      e.preventDefault();
      setOpen(true);
      setActive(a => Math.min(a + 1, suggestions.length - 1));
    } else if (e.key === "ArrowUp" && suggestions.length) {
      e.preventDefault();
      setActive(a => Math.max(a - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const s = open ? suggestions[active] : null;
      if (s && !((s.type !== "free") && !s.email)) pick(s);
      else commitText();
    } else if ((e.key === "," || e.key === ";") && text.trim()) {
      e.preventDefault();
      commitText();
    } else if (e.key === " " && isValidEmail(text)) {
      e.preventDefault();
      commitText();
    } else if (e.key === "Backspace" && !text && value.length) {
      onChange(value.slice(0, -1));
    } else if (e.key === "Escape" && open) {
      e.stopPropagation();
      setOpen(false);
    }
  }

  return (
    <div className={`flex items-start gap-2 py-1.5 ${invalid ? "border border-red-400 bg-red-50/40 rounded-lg px-1.5 my-0.5" : "border-b border-slate-200"}`} dir="rtl">
      <label htmlFor={id} title={hint} className="text-xs text-slate-500 w-10 pt-1.5 flex-shrink-0">{label}</label>
      <div className="flex-1 min-w-0 relative">
        <div className="flex flex-wrap items-center gap-1" onClick={() => inputRef.current?.focus()}>
          {value.map(r => {
            const bad = !isValidEmail(r.email);
            return (
              <span key={r.email} title={bad ? "כתובת לא תקינה" : r.email}
                className={`inline-flex items-center gap-1 text-xs rounded-full px-2 py-0.5 border ${bad
                  ? "bg-red-50 border-red-300 text-red-700"
                  : r.kind === "free" ? "bg-slate-100 border-slate-300 text-slate-700" : "bg-blue-50 border-blue-200 text-blue-800"}`}>
                {r.kind === "free" && !bad && <span aria-hidden="true">✉</span>}
                <span className="truncate max-w-[220px]" dir={r.kind === "free" ? "ltr" : undefined}>{chipText(r)}</span>
                {bad && <span className="text-[10px]">· כתובת לא תקינה</span>}
                {!disabled && (
                  <button type="button" aria-label={`הסר את ${chipText(r)}`} className="text-slate-400 hover:text-red-600 leading-none"
                    onClick={e => { e.stopPropagation(); onChange(value.filter(x => x.email !== r.email)); }}>✕</button>
                )}
              </span>
            );
          })}
          <input
            ref={inputRef}
            id={id}
            type="text"
            role="combobox"
            aria-expanded={open && suggestions.length > 0}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-invalid={invalid || undefined}
            aria-describedby={invalid && errorText ? `${id}-error` : undefined}
            autoComplete="off"
            autoFocus={autoFocus}
            disabled={disabled}
            value={text}
            placeholder={value.length ? "" : (placeholder ?? "שם, תפקיד או כתובת מייל")}
            title={hint}
            onChange={e => { setText(e.target.value); setOpen(true); setActive(0); }}
            onKeyDown={onKeyDown}
            // A name typed but never picked ("דנית" + "שליחה"): when the window brings the cursor
            // back here, the matching suggestions open again so one click picks the recipient.
            onFocus={() => { if (text.trim()) { setOpen(true); setActive(0); } }}
            onPaste={e => {
              const pasted = e.clipboardData.getData("text");
              const found = pasted.match(EMAIL_IN_TEXT_RE);
              if (found && (found.length > 1 || /[\s,;<]/.test(pasted.trim()))) {
                e.preventDefault();
                add(found.map(m => recipientFromEmail(m, contacts, users)));
                setText("");
                setOpen(false);
              }
            }}
            // Leaving the field: a typed address becomes a chip at once (so "שליחה" right after
            // typing it includes it); half-typed text such as "רינ" stays as text, never a red chip.
            // A suggestion click doesn't blur (its onMouseDown prevents it).
            onBlur={() => { setOpen(false); if (isValidEmail(text)) commitText(); }}
            className="flex-1 min-w-[140px] text-sm bg-transparent outline-none py-1"
          />
        </div>
        {invalid && errorText && (
          <p id={`${id}-error`} role="alert" className="text-[11px] text-red-600 mt-0.5">{errorText}</p>
        )}
        {open && suggestions.length > 0 && (
          <ul id={listId} role="listbox" aria-label="הצעות לנמענים"
            className="absolute z-20 top-full mt-1 right-0 left-0 bg-white border border-slate-200 rounded-xl shadow-xl py-1 max-h-64 overflow-y-auto">
            {suggestions.map((s, i) => {
              const blocked = s.type !== "free" && !s.email;
              return (
                <li key={`${s.type}-${s.email || s.name}-${i}`} role="option" aria-selected={i === active} aria-disabled={blocked || undefined}
                  onMouseDown={e => { e.preventDefault(); if (!blocked) pick(s); }}
                  onMouseEnter={() => setActive(i)}
                  className={`px-3 py-1.5 text-sm flex flex-col ${blocked ? "cursor-not-allowed opacity-60" : "cursor-pointer"} ${i === active && !blocked ? "bg-blue-50" : ""}`}>
                  {s.type === "free" ? (
                    <span>הוסף את <span dir="ltr" className="font-semibold">{s.email}</span></span>
                  ) : (
                    <>
                      <span className="font-semibold text-slate-800">
                        {s.name}
                        <span className="font-normal text-slate-500"> · {s.type === "contact" ? s.label : "משתמש/ת בארגון"}</span>
                      </span>
                      {s.email
                        ? <span dir="ltr" className="text-xs text-slate-500 text-right">{s.email}</span>
                        : <span className="text-xs text-amber-700">
                            {s.type === "contact"
                              ? "אין כתובת מייל לאיש קשר זה בטבלת אנשי הקשר — ניתן להוסיף בכרטיס בית הספר"
                              : "אין כתובת מייל למשתמש זה"}
                          </span>}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {trailing}
    </div>
  );
}
