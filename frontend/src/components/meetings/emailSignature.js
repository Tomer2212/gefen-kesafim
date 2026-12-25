import { Node } from "@tiptap/react";

// The signature at the bottom of a meeting-note / card email: one block the window can find again
// (the "הוסף חתימה" checkbox removes / restores it). Stored and sent as
// <div data-type="signature">…</div> — kept by the sanitizer (rich_html: div + data-type) and given
// its top line in the email by tasks_router._RichEmailRewriter.
export const EmailSignature = Node.create({
  name: "emailSignature",
  group: "block",
  content: "block+",
  defining: true,
  parseHTML() {
    return [{ tag: 'div[data-type="signature"]' }];
  },
  renderHTML() {
    return ["div", { "data-type": "signature", class: "email-signature" }, 0];
  },
});

export const SIGNATURE_EXTENSIONS = [EmailSignature];

export function hasSignatureBlock(html) {
  return /data-type="signature"/.test(html || "");
}

export function signatureBlockHtml(signatureHtml) {
  return `<div data-type="signature">${signatureHtml}</div>`;
}

// Body + signature for a new email: an empty line, then the signature.
export function withSignature(bodyHtml, signatureHtml) {
  if (!signatureHtml || hasSignatureBlock(bodyHtml)) return bodyHtml || "";
  return `${bodyHtml || ""}<p></p>${signatureBlockHtml(signatureHtml)}`;
}

// In the open editor: remove the signature block / put it back at the end.
export function removeSignatureFromEditor(editor) {
  if (!editor) return;
  const ranges = [];
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "emailSignature") { ranges.push({ from: pos, to: pos + node.nodeSize }); return false; }
    return true;
  });
  if (!ranges.length) return;
  let tr = editor.state.tr;
  for (const r of ranges.reverse()) tr = tr.delete(r.from, r.to);
  editor.view.dispatch(tr);
}

export function addSignatureToEditor(editor, signatureHtml) {
  if (!editor || !signatureHtml) return;
  removeSignatureFromEditor(editor);
  editor.chain().insertContentAt(editor.state.doc.content.size, `<p></p>${signatureBlockHtml(signatureHtml)}`).run();
}
