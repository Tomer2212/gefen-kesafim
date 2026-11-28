import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const MARGIN = 8;
const GAP = 4;

// A row's actions menu (⋮ / ⋯ / ↔) in a table. A plain `position: absolute` dropdown is clipped
// by the table's scroll container (`overflow-auto`), so near the last rows it can't be seen —
// this renders into <body> with `position: fixed`, from the anchor's bounding rect.
// Opens below the anchor; when it doesn't fit there and there is more room above, it opens
// above. Anchored to the anchor's right edge and grows leftward, pulled back in when it would
// cross the viewport's left edge. Closes on an outside click, Escape and any scroll.
// Being at the end of <body>, it is out of the page's Tab order, so it takes focus itself:
// the first item is focused on open, ↑/↓ move between items, and Escape / Tab close it and
// return focus to the anchor's button.
export default function RowActionsMenu({ anchorRef, onClose, children, className = "min-w-[200px]" }) {
  const [pos, setPos] = useState(null);
  const menuRef = useRef(null);

  useLayoutEffect(() => {
    if (!anchorRef?.current) { setPos(null); return; }
    const rect = anchorRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + GAP, right: window.innerWidth - rect.right, placed: false });
  }, [anchorRef]);

  // Placed ONCE, from the measured size: a fixed box positioned by `right` alone shrink-wraps
  // to the space left of it, so re-deriving the position from its width on every render fed
  // back into itself ("Maximum update depth exceeded"). `w-max` below also pins the width.
  useLayoutEffect(() => {
    if (!pos || pos.placed || !menuRef.current || !anchorRef?.current) return;
    const menu = menuRef.current.getBoundingClientRect();
    const anchor = anchorRef.current.getBoundingClientRect();
    const spaceBelow = window.innerHeight - anchor.bottom - GAP - MARGIN;
    const spaceAbove = anchor.top - GAP - MARGIN;
    let top = pos.top;
    if (menu.height > spaceBelow && spaceAbove > spaceBelow) {
      top = Math.max(MARGIN, anchor.top - GAP - menu.height);
    } else {
      top = Math.max(MARGIN, Math.min(top, window.innerHeight - MARGIN - menu.height));
    }
    const overflowLeft = MARGIN - menu.left;
    const right = overflowLeft > 1 ? pos.right - overflowLeft : pos.right;
    setPos({ top, right, placed: true });
  }, [pos, anchorRef]);

  useEffect(() => {
    if (!pos?.placed) return;
    const items = menuItems(menuRef.current);
    // role="menu" needs menuitem children; callers pass plain buttons.
    items.forEach(b => { if (!b.hasAttribute("role")) b.setAttribute("role", "menuitem"); });
    items[0]?.focus({ preventScroll: true });
  }, [pos?.placed]);

  function focusAnchor() {
    const anchor = anchorRef?.current;
    (anchor?.matches("button") ? anchor : anchor?.querySelector("button"))?.focus({ preventScroll: true });
  }

  function handleKeyDown(e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const items = menuItems(menuRef.current);
      if (!items.length) return;
      const i = items.indexOf(document.activeElement);
      const step = e.key === "ArrowDown" ? 1 : -1;
      items[(i + step + items.length) % items.length].focus({ preventScroll: true });
    } else if (e.key === "Tab") {
      e.preventDefault();
      onClose();
      focusAnchor();
    }
  }

  useEffect(() => {
    function onDown(e) {
      if (!menuRef.current?.contains(e.target) && !anchorRef?.current?.contains(e.target)) onClose();
    }
    function onKey(e) {
      if (e.key !== "Escape") return;
      const inMenu = menuRef.current?.contains(document.activeElement);
      onClose();
      if (inMenu) focusAnchor();
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [onClose, anchorRef]);

  useEffect(() => {
    const hide = e => { if (!menuRef.current?.contains(e.target)) onClose(); };
    window.addEventListener("scroll", hide, { capture: true, passive: true });
    return () => window.removeEventListener("scroll", hide, { capture: true });
  }, [onClose]);

  if (!pos) return null;
  return createPortal(
    <div ref={menuRef} role="menu" dir="rtl" onKeyDown={handleKeyDown}
      className={`fixed z-[9999] bg-white border border-slate-200 rounded-xl shadow-lg py-1 w-max overflow-y-auto ${className}`}
      style={{ top: pos.top, right: pos.right, maxHeight: window.innerHeight - 2 * MARGIN, visibility: pos.placed ? "visible" : "hidden" }}>
      {children}
    </div>,
    document.body,
  );
}

function menuItems(menu) {
  return [...(menu?.querySelectorAll("button:not([disabled])") ?? [])];
}
