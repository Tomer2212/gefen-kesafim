import { useEffect, useRef, useState } from "react";

// Four resizable panels in a 2×2 grid (right column = panels[0], panels[2]; left = panels[1], panels[3]).
// Each panel can be shown alone ("focus", not saved) or hidden; sizes + hidden panels are kept per
// browser (localStorage). Hidden panels stay mounted (display: none) — their children may report
// data to the page (e.g. RoundFieldDays' onData) and keep their own state.
// `swappable`: a panel is dragged by its title onto another one and the two trade places; the
// order is kept in the same layout (`order`, panel keys) and "איפוס תצוגה" restores it.

const DEFAULT_LAYOUT = { col: 50, row: 50, hidden: [] };
const MIN_PCT = 20;
const clamp = v => Math.min(100 - MIN_PCT, Math.max(MIN_PCT, v));

function readLayout(key) {
  try {
    const v = JSON.parse(localStorage.getItem(key) || "null");
    if (v && typeof v === "object") {
      return {
        col: clamp(Number(v.col) || 50),
        row: clamp(Number(v.row) || 50),
        hidden: Array.isArray(v.hidden) ? v.hidden.filter(k => typeof k === "string") : [],
        ...(Array.isArray(v.order) && v.order.every(k => typeof k === "string") ? { order: v.order } : {}),
      };
    }
  } catch { /* private window / blocked storage */ }
  return DEFAULT_LAYOUT;
}

// The layout state, owned by the page so it can bring a panel into view (reveal) before
// scrolling to something inside it.
export function useQuadrantLayout(storageKey) {
  const [layout, setLayout] = useState(() => readLayout(storageKey));
  const [focus, setFocus] = useState(null);
  useEffect(() => {
    try { localStorage.setItem(storageKey, JSON.stringify(layout)); } catch { /* ignore */ }
  }, [storageKey, layout]);

  // Un-hides the panel, and if another panel is shown alone, shows this one instead.
  function reveal(key) {
    setLayout(l => (l.hidden.includes(key) ? { ...l, hidden: l.hidden.filter(k => k !== key) } : l));
    setFocus(f => (f && f !== key ? key : f));
  }
  return { layout, setLayout, focus, setFocus, reveal };
}

function useIsWide() {
  const query = "(min-width: 1024px)";
  const [wide, setWide] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setWide(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return wide;
}

export function QuadrantTile({ label, value, sub, tone = "text-slate-800", title }) {
  return (
    <div title={title} className="bg-white rounded-xl shadow-sm border border-slate-100 px-4 py-2.5 min-w-[120px] shrink-0">
      <div className="text-xs text-slate-500 whitespace-nowrap">{label}</div>
      <div className={`text-2xl font-bold leading-tight ${tone}`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-500 whitespace-nowrap">{sub}</div>}
    </div>
  );
}

// While dragging, the size lives in RoundQuadrants' own state (onDrag) and reaches the page's
// layout only on release (onChange) — otherwise every pointer move would re-render the whole page
// (tables of hundreds of schools) and rewrite localStorage.
function Separator({ orientation, value, label, onDrag, onChange, containerRef }) {
  const vertical = orientation === "vertical";
  const last = useRef(null);
  function at(e) {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect) return null;
    // RTL: the first column is on the right, so its width grows as the pointer moves left.
    return clamp(vertical
      ? ((rect.right - e.clientX) / rect.width) * 100
      : ((e.clientY - rect.top) / rect.height) * 100);
  }
  function onPointerDown(e) {
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    last.current = null;
  }
  function onPointerMove(e) {
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const v = at(e);
    if (v === null) return;
    last.current = v;
    onDrag(v);
  }
  function onPointerUp() {
    if (last.current !== null) onChange(last.current);
    last.current = null;
  }
  function onKeyDown(e) {
    const step = { ArrowLeft: 5, ArrowRight: -5, ArrowDown: 5, ArrowUp: -5 }[e.key];
    if (step === undefined || (vertical !== (e.key === "ArrowLeft" || e.key === "ArrowRight"))) return;
    e.preventDefault();
    onChange(clamp(value + step));
  }
  return (
    <div role="separator" tabIndex={0} aria-orientation={vertical ? "vertical" : "horizontal"} aria-label={label}
      aria-valuenow={Math.round(value)} aria-valuemin={MIN_PCT} aria-valuemax={100 - MIN_PCT}
      onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
      onKeyDown={onKeyDown}
      className={`group shrink-0 flex items-center justify-center touch-none focus:outline-none ${vertical ? "w-[18px] cursor-col-resize" : "h-[18px] cursor-row-resize"}`}>
      <span aria-hidden="true" className={`rounded-full bg-slate-200 group-hover:bg-blue-400 group-focus:bg-blue-500 transition-colors ${vertical ? "w-1 h-12" : "h-1 w-12"}`} />
    </div>
  );
}

// "Show only this panel" / "back to the full view" — also used by the school card's sections.
export function FocusToggleButton({ focused, title, onClick, ...rest }) {
  const text = focused ? "חזרה לתצוגה המלאה" : `הצג רק את ${title}`;
  return (
    <button type="button" onClick={onClick} title={text} aria-label={text} {...rest}
      className="w-7 h-7 rounded-lg text-slate-500 hover:bg-white hover:text-slate-800 flex items-center justify-center shrink-0">
      <svg aria-hidden="true" viewBox="0 0 20 20" className="w-4 h-4" fill="none" stroke="currentColor" strokeWidth="1.8">
        {focused
          ? <path d="M8 3v5H3M12 3v5h5M8 17v-5H3M12 17v-5h5" />
          : <path d="M3 8V3h5M17 8V3h-5M3 12v5h5M17 12v5h-5" />}
      </svg>
    </button>
  );
}

function Panel({ panel, wide, visible, style, focused, canHide, onFocus, onHide, swap }) {
  const sectionRef = useRef(null);
  // swap = {dragging, over, onStart, onEnd, onOver, onLeave, onDrop} when panels can trade places.
  const dropProps = swap ? {
    onDragOver: e => { if (swap.dragging && swap.dragging !== panel.key) { e.preventDefault(); swap.onOver(panel.key); } },
    onDragLeave: e => { if (!e.currentTarget.contains(e.relatedTarget)) swap.onLeave(panel.key); },
    onDrop: e => { e.preventDefault(); swap.onDrop(panel.key); },
  } : {};
  const dropTarget = swap && swap.over === panel.key && swap.dragging && swap.dragging !== panel.key;
  return (
    <section ref={sectionRef} id={`quadrant-${panel.key}`} aria-labelledby={`quadrant-${panel.key}-title`} style={visible ? style : { display: "none" }}
      {...dropProps}
      className={`flex flex-col min-h-0 min-w-0 bg-slate-50/70 border rounded-2xl overflow-hidden transition-[opacity,box-shadow] ${wide ? "" : "mb-[18px]"} ${
        dropTarget ? "border-blue-500 ring-4 ring-blue-300/60" : "border-black"} ${swap?.dragging === panel.key ? "opacity-40" : ""}`}>
      <div className="shrink-0 px-4 pt-3 pb-2 flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <h3 id={`quadrant-${panel.key}-title`}
            {...(swap ? {
              draggable: true,
              title: "גררו את הכותרת אל אזור אחר כדי להחליף ביניהם מקום",
              onDragStart: e => {
                e.dataTransfer.effectAllowed = "move";
                // A private type, not text/plain — a text field the title is released over (in its own
                // panel too) would otherwise paste the panel's key into itself.
                e.dataTransfer.setData("application/x-quadrant-panel", panel.key);
                // The whole panel follows the pointer, not just its title.
                if (sectionRef.current) e.dataTransfer.setDragImage(sectionRef.current, 40, 20);
                swap.onStart(panel.key);
              },
              onDragEnd: swap.onEnd,
            } : {})}
            className={`font-bold text-slate-800 text-[1.5em] leading-tight ${swap ? "cursor-grab active:cursor-grabbing select-none" : ""}`}>{panel.title}</h3>
          <span className="flex items-center gap-1">
            <FocusToggleButton focused={focused} title={panel.title} onClick={onFocus} />
            {!focused && canHide && (
              <button type="button" onClick={onHide} title={`הסתר את ${panel.title}`} aria-label={`הסתר את ${panel.title}`}
                className="w-7 h-7 rounded-lg text-slate-500 hover:bg-white hover:text-slate-800 flex items-center justify-center">
                <svg aria-hidden="true" viewBox="0 0 20 20" className="w-4 h-4" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M4 10h12" /></svg>
              </button>
            )}
          </span>
        </div>
        {panel.tiles && <div className="flex gap-2.5 overflow-x-auto pb-1">{panel.tiles}</div>}
      </div>
      <div className={`flex-1 min-h-0 overflow-auto px-4 pb-4 ${wide ? "" : "max-h-[75vh]"}`}>{panel.body}</div>
    </section>
  );
}

export default function RoundQuadrants({ panels: given, control, swappable = false }) {
  const { layout: saved, setLayout, focus, setFocus } = control;
  const [drag, setDrag] = useState(null); // {col} | {row} while a separator is dragged
  const [swapDrag, setSwapDrag] = useState(null); // {key, over} while a panel's title is dragged
  const layout = drag ? { ...saved, ...drag } : saved;
  const wide = useIsWide();
  const containerRef = useRef(null);
  const visible = key => (focus ? key === focus : !layout.hidden.includes(key));
  // The saved order applies only while it names exactly these panels (never a stale/foreign list).
  const keys = given.map(p => p.key);
  const order = swappable && layout.order?.length === keys.length && keys.every(k => layout.order.includes(k)) ? layout.order : keys;
  const panels = order.map(k => given.find(p => p.key === k));
  const [p0, p1, p2, p3] = panels;
  function swapWith(target) {
    const from = swapDrag?.key;
    setSwapDrag(null);
    if (!from || from === target) return;
    const next = [...order];
    const i = next.indexOf(from), j = next.indexOf(target);
    [next[i], next[j]] = [next[j], next[i]];
    setLayout(l => ({ ...l, order: next }));
  }
  const swap = swappable && !focus ? {
    dragging: swapDrag?.key, over: swapDrag?.over,
    onStart: key => setSwapDrag({ key, over: null }),
    onEnd: () => setSwapDrag(null),
    onOver: key => setSwapDrag(d => (d && d.over !== key ? { ...d, over: key } : d)),
    onLeave: key => setSwapDrag(d => (d && d.over === key ? { ...d, over: null } : d)),
    onDrop: swapWith,
  } : null;
  const colAVis = visible(p0.key) || visible(p2.key);
  const colBVis = visible(p1.key) || visible(p3.key);
  const hiddenPanels = panels.filter(p => layout.hidden.includes(p.key));
  // The last visible panel can't be hidden — that would leave an empty area.
  const canHide = panels.filter(p => !layout.hidden.includes(p.key)).length > 1;
  const isDefault = layout.col === 50 && layout.row === 50 && !layout.hidden.length && order.every((k, i) => k === keys[i]);

  function panelStyle(top, bottom, isTop) {
    if (!wide) return {};
    const both = visible(top.key) && visible(bottom.key);
    if (!both) return { flex: "1 1 0" };
    return isTop ? { height: `${layout.row}%`, flex: "none" } : { flex: "1 1 0" };
  }
  function colStyle(mine, other) {
    if (!wide) return {};
    if (!mine) return { display: "none" };
    if (!other || mine === "b") return { flex: "1 1 0" };
    return { width: `${layout.col}%`, flex: "none" };
  }
  const renderPanel = (p, style) => (
    <Panel key={p.key} panel={p} wide={wide} visible={visible(p.key)} style={style} focused={focus === p.key} canHide={canHide} swap={swap}
      onFocus={() => setFocus(f => (f === p.key ? null : p.key))}
      onHide={() => setLayout(l => ({ ...l, hidden: [...new Set([...l.hidden, p.key])] }))} />
  );
  const setRow = row => { setDrag(null); setLayout(l => ({ ...l, row })); };
  const setCol = col => { setDrag(null); setLayout(l => ({ ...l, col })); };

  return (
    <div className="flex flex-col gap-2">
      {(hiddenPanels.length > 0 || !isDefault || focus) && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
          {focus && (
            <button type="button" onClick={() => setFocus(null)} className="px-2.5 py-1 rounded-lg bg-blue-50 text-blue-700 hover:bg-blue-100">
              חזרה לתצוגה המלאה
            </button>
          )}
          {!focus && hiddenPanels.length > 0 && (
            <>
              <span>חלקים מוסתרים:</span>
              {hiddenPanels.map(p => (
                <button key={p.key} type="button" aria-label={`החזר את ${p.title}`}
                  onClick={() => setLayout(l => ({ ...l, hidden: l.hidden.filter(k => k !== p.key) }))}
                  className="px-2.5 py-1 rounded-lg bg-white border border-slate-300 hover:bg-slate-50">
                  {p.title} <span aria-hidden="true">↺</span>
                </button>
              ))}
            </>
          )}
          {!focus && !isDefault && (
            <button type="button" onClick={() => setLayout(DEFAULT_LAYOUT)} className="text-blue-700 hover:underline">איפוס תצוגה</button>
          )}
        </div>
      )}
      <div ref={containerRef} className={wide ? "flex h-[calc(100vh-140px)] min-h-[600px]" : "flex flex-col"}>
        <div className="flex flex-col min-w-0 min-h-0" style={colStyle(colAVis && "a", colBVis)}>
          {renderPanel(p0, panelStyle(p0, p2, true))}
          {wide && visible(p0.key) && visible(p2.key) && (
            <Separator orientation="horizontal" value={layout.row} label="שינוי הגובה של החלקים העליונים" onDrag={row => setDrag({ row })} onChange={setRow} containerRef={containerRef} />
          )}
          {renderPanel(p2, panelStyle(p0, p2, false))}
        </div>
        {wide && colAVis && colBVis && (
          <Separator orientation="vertical" value={layout.col} label="שינוי הרוחב של העמודות" onDrag={col => setDrag({ col })} onChange={setCol} containerRef={containerRef} />
        )}
        <div className="flex flex-col min-w-0 min-h-0" style={colStyle(colBVis && "b", colAVis)}>
          {renderPanel(p1, panelStyle(p1, p3, true))}
          {wide && visible(p1.key) && visible(p3.key) && (
            <Separator orientation="horizontal" value={layout.row} label="שינוי הגובה של החלקים העליונים" onDrag={row => setDrag({ row })} onChange={setRow} containerRef={containerRef} />
          )}
          {renderPanel(p3, panelStyle(p1, p3, false))}
        </div>
      </div>
    </div>
  );
}
