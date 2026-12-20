import { useRef, useState } from "react";
import { FolderOpen, Trash2 } from "lucide-react";
import { buildAuthorColorMap, canEditSegment, formatUpdateDate } from "./SchoolNotesModal";
import { useFocusTrap } from "../hooks/useFocusTrap";

// Mirrors schools_router._school_file_delete_refusal: the owner deletes any file; otherwise only
// with can_delete_school_files — an advisor their own files, a manager any file a manager/advisor
// uploaded (never the owner's, nor one whose uploader is unknown).
function canDeleteFile(currentUser, file) {
  if (!currentUser) return false;
  if (currentUser.role === "owner") return true;
  if (!currentUser.can_delete_school_files) return false;
  if (file.author_id === currentUser.id) return currentUser.role === "manager" || currentUser.role === "advisor";
  return currentUser.role === "manager" && (file.author_role === "manager" || file.author_role === "advisor");
}

// Mounted only while open, so useFocusTrap focuses "ביטול" first: Enter / Esc / a backdrop click
// all keep the file.
function DeleteFileConfirmDialog({ file, currentUser, onCancel, onConfirm }) {
  const [deleting, setDeleting] = useState(false);
  const { ref, handleKeyDown } = useFocusTrap(deleting ? () => {} : onCancel);
  const uploadedByOther = file.author_id !== currentUser?.id;
  async function confirm() {
    setDeleting(true);
    try {
      await onConfirm();
    } finally {
      setDeleting(false);
    }
  }
  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 backdrop-blur-sm" style={{ zIndex: 70 }} dir="rtl"
      onClick={e => { if (e.target === e.currentTarget && !deleting) onCancel(); }}>
      <div ref={ref} role="alertdialog" aria-modal="true" aria-labelledby="delete-file-confirm-title" aria-describedby="delete-file-confirm-desc"
        onKeyDown={handleKeyDown}
        className="glass-card rounded-2xl p-6 w-[420px] max-w-[calc(100vw-32px)] flex flex-col gap-4">
        <h2 id="delete-file-confirm-title" className="text-base font-bold text-slate-800 text-center">מחיקת קובץ לצמיתות</h2>
        <div id="delete-file-confirm-desc" className="text-sm text-slate-600 text-center leading-relaxed flex flex-col gap-1.5">
          <p>
            הקובץ <strong className="break-all">{file.file_name}</strong> יימחק לצמיתות מכרטיס בית הספר, ולא ניתן יהיה לשחזר אותו.
          </p>
          {uploadedByOther && file.author_name && (
            <p>הקובץ הועלה על ידי <strong>{file.author_name}</strong>.</p>
          )}
          <p className="text-xs text-slate-500">המחיקה תתועד ב"תיעוד פעולות" של בית הספר.</p>
        </div>
        <div className="flex gap-3 justify-center mt-1">
          <button type="button" onClick={onCancel} disabled={deleting}
            className="px-6 py-2 rounded-full border border-slate-300 hover:border-slate-400 text-slate-600 text-sm font-semibold transition-colors">
            ביטול
          </button>
          <button type="button" onClick={confirm} disabled={deleting}
            className="px-6 py-2 rounded-full bg-red-600 hover:bg-red-700 disabled:opacity-60 text-white text-sm font-semibold transition-colors">
            {deleting ? "מוחק..." : "מחק לצמיתות"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function FilesThread({ files, currentUser, onUpload, onEditDescription, onDelete, onDownload, title, headerAction }) {
  const [editDraft, setEditDraft] = useState(null); // { fileId, text }
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [pendingDelete, setPendingDelete] = useState(null); // the file whose delete awaits confirmation
  const fileInputRef = useRef(null);

  // Reuse the same color-by-author logic as NotesThread by wrapping each file
  // as a single-segment "group" — buildAuthorColorMap only cares about
  // author_id/created_at across the flattened segments.
  const authorColorMap = buildAuthorColorMap(files.map(f => ({ segments: [f] })));

  async function handleFileChosen(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setSaving(true); setError("");
    try {
      await onUpload(file, "");
    } catch {
      setError("העלאת הקובץ נכשלה — נסה שוב");
    } finally {
      setSaving(false);
    }
  }

  async function saveEdit(fileId, text) {
    const description = (text || "").trim();
    setEditDraft(null);
    setSaving(true); setError("");
    try {
      await onEditDescription(fileId, description);
    } catch {
      setEditDraft({ fileId, text }); // keep the edit open with what was typed
      setError("עריכת התיאור נכשלה — אין הרשאה או שגיאה זמנית");
    } finally {
      setSaving(false);
    }
  }

  async function confirmDelete() {
    const file = pendingDelete;
    setError("");
    try {
      await onDelete(file.id);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? `מחיקת הקובץ נכשלה — ${detail}` : "מחיקת הקובץ נכשלה — שגיאה זמנית, נסה שוב");
    } finally {
      setPendingDelete(null);
    }
  }

  const addButton = (
    <>
      <input ref={fileInputRef} type="file" className="hidden" onChange={handleFileChosen} aria-label="בחירת קובץ להעלאה" />
      <button type="button" onClick={() => fileInputRef.current?.click()} disabled={saving}
        className="border border-slate-300 hover:border-slate-400 text-slate-700 bg-white text-xs font-semibold px-3.5 py-2 rounded-lg transition-all">
        + הוסף קובץ
      </button>
    </>
  );

  return (
    <div className="flex flex-col">
      {title ? (
        <div className="flex items-center justify-between bg-white border-b border-black/20 px-4 py-3">
          <p className="text-[23px] font-bold text-black flex items-center gap-2">{title}</p>
          <span className="flex items-center gap-2">{addButton}{headerAction}</span>
        </div>
      ) : (
        <div className="mb-2">{addButton}</div>
      )}

      <div className={title ? "flex flex-col gap-2 px-4 py-4" : "flex flex-col gap-2"}>
      {error && <div role="alert" className="text-xs text-red-600">{error}</div>}

      <table className="w-full text-sm border border-slate-200 border-collapse font-sans" dir="rtl">
        <thead>
          <tr className="bg-slate-100 divide-x divide-slate-200">
            <th scope="col" className="text-right text-xs font-semibold text-gray-700 px-3 py-3" style={{ width: "110px" }}>תאריך</th>
            <th scope="col" className="text-right text-xs font-semibold text-gray-700 px-3 py-3" style={{ width: "120px" }}>משתמש</th>
            <th scope="col" className="text-right text-xs font-semibold text-gray-700 px-3 py-3">תיאור</th>
            <th scope="col" className="text-right text-xs font-semibold text-gray-700 px-3 py-3" style={{ width: "200px" }}>קובץ</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-200">
          {files.length === 0 && (
            <tr>
              <td colSpan={4} className="px-3 py-6">
                <div className="flex flex-col items-center gap-1.5 text-slate-400">
                  <FolderOpen className="w-5 h-5 opacity-40" aria-hidden="true" />
                  <span className="text-xs">אין עדיין קבצים</span>
                </div>
              </td>
            </tr>
          )}
          {files.map(f => {
            const editable = canEditSegment(currentUser, f);
            const deletable = canDeleteFile(currentUser, f);
            const isEditing = editDraft?.fileId === f.id;
            const color = authorColorMap[f.author_id];
            return (
              <tr key={f.id} className="divide-x divide-slate-200 even:bg-slate-100/80 hover:bg-blue-50/60 transition-colors">
                <td className="px-3 py-3 align-top">
                  <div className="text-sm px-2 py-1 rounded" style={{ background: color?.bg, color: color?.text }}>
                    {formatUpdateDate(f.created_at)}
                  </div>
                </td>
                <td className="px-3 py-3 align-top">
                  <div className="text-sm px-2 py-1 rounded" style={{ background: color?.bg, color: color?.text }}>
                    {f.author_name || "—"}
                  </div>
                </td>
                <td className="px-3 py-3 align-top">
                  <div className="text-sm px-2 py-1 rounded flex items-start justify-between gap-2"
                    style={{ background: color?.bg, color: color?.text }}
                    onClick={() => {
                      if (!editable) return;
                      setEditDraft({ fileId: f.id, text: f.description || "" });
                    }}>
                    {isEditing ? (
                      <>
                        <label htmlFor={`edit-file-desc-${f.id}`} className="sr-only">עריכת תיאור הקובץ</label>
                        <textarea id={`edit-file-desc-${f.id}`} rows={2} autoFocus
                          className="w-full text-xs border border-slate-300 rounded p-1" dir="rtl"
                          value={editDraft.text} onClick={e => e.stopPropagation()}
                          onChange={e => setEditDraft(d => ({ ...d, text: e.target.value }))}
                          onBlur={() => saveEdit(f.id, editDraft.text)} />
                      </>
                    ) : (
                      <span className="flex-1" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                        {f.description || "—"}
                      </span>
                    )}
                  </div>
                </td>
                <td className="px-3 py-3 align-top">
                  <div className="flex items-center justify-between gap-2">
                    <button type="button" onClick={() => onDownload(f.id, f.file_name)} title={f.file_name}
                      className="text-sm text-blue-600 hover:underline truncate min-w-0 text-right">
                      {f.file_name}
                    </button>
                    {deletable && (
                      <button type="button" aria-label={`מחק את הקובץ ${f.file_name}`} title="מחיקת הקובץ"
                        onClick={() => setPendingDelete(f)}
                        className="flex-shrink-0 p-1 rounded text-slate-400 hover:text-red-600 hover:bg-red-50 transition-colors">
                        <Trash2 className="w-4 h-4" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      </div>
      {pendingDelete && (
        <DeleteFileConfirmDialog file={pendingDelete} currentUser={currentUser}
          onCancel={() => setPendingDelete(null)} onConfirm={confirmDelete} />
      )}
    </div>
  );
}
