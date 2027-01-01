import { useId, useState } from "react";
import { createPortal } from "react-dom";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { OTHER_SOFTWARE_TEXT, SOFTWARE_CHOICES, UPLOAD_GUIDES } from "./uploadGuides";

// A screenshot shown full size. Portaled to <body>: the upload page sits inside a glass card,
// whose backdrop-filter would trap a fixed overlay inside it.
function ImageZoom({ src, alt, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const titleId = useId();
  return createPortal(
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/70 p-4" dir="rtl"
      onClick={onClose}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId}
        // Esc must close only the picture, not a window it was opened from.
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        onClick={e => e.stopPropagation()}
        className="bg-white rounded-2xl shadow-2xl p-3 max-w-5xl w-full max-h-[92vh] flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <h2 id={titleId} className="text-sm font-semibold text-slate-700">{alt}</h2>
          <button type="button" onClick={onClose}
            className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs font-semibold text-slate-600 hover:bg-slate-50">
            סגירה
          </button>
        </div>
        <img src={src} alt={alt} className="w-full h-auto object-contain overflow-auto min-h-0" />
      </div>
    </div>,
    document.body,
  );
}

function GuideSteps({ guide, large = false, showTitle = true }) {
  const [zoom, setZoom] = useState(null);
  return (
    <>
      {showTitle && <p className="text-sm font-semibold text-slate-800 mb-2">{guide.title}</p>}
      <ol className={`list-decimal pr-5 text-slate-700 ${large ? "space-y-4 text-base" : "space-y-2 text-sm"}`}>
        {guide.steps.map((step, i) => (
          <li key={i}>
            <p className="leading-relaxed">{step.text}</p>
            {step.image && (
              <button type="button" onClick={() => setZoom(step)}
                aria-label={`הגדלת התמונה: ${step.alt}`}
                className="mt-1.5 block w-full rounded-lg border border-slate-200 overflow-hidden hover:border-blue-400 transition-colors">
                <img src={step.image} alt="" aria-hidden="true" className="w-full h-auto" loading="lazy" />
                <span className="block text-xs text-blue-700 py-1 bg-slate-50">לחצו להגדלה</span>
              </button>
            )}
          </li>
        ))}
      </ol>
      {guide.check && (
        <div className={`mt-3 space-y-1.5 ${large ? "text-base" : "text-sm"}`}>
          <p className="font-semibold text-slate-700">איך יודעים שהורדתם נכון?</p>
          <p className="text-green-800 bg-green-50 border border-green-200 rounded-lg px-3 py-1.5">
            <span aria-hidden="true">✓ </span>נכון: {guide.check.right}
          </p>
          <p className="text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-1.5">
            <span aria-hidden="true">✗ </span>לא נכון: {guide.check.wrong}
          </p>
        </div>
      )}
      {zoom && <ImageZoom src={zoom.image} alt={zoom.alt} onClose={() => setZoom(null)} />}
    </>
  );
}

// The school card has no finance software: ask which one, then explain that one.
function SoftwarePicker({ large = false }) {
  const [software, setSoftware] = useState(null);
  const groupId = useId();
  return (
    <>
      <p id={groupId} className="text-sm font-semibold text-slate-800 mb-2">באיזו תוכנת כספים אתם עובדים?</p>
      <div role="group" aria-labelledby={groupId} className="flex flex-wrap gap-2 mb-3">
        {SOFTWARE_CHOICES.map(c => (
          <button key={c.key} type="button" onClick={() => setSoftware(c.key)} aria-pressed={software === c.key}
            className={`px-3 py-1.5 rounded-lg border text-xs font-semibold transition-colors ${
              software === c.key ? "bg-blue-600 border-blue-600 text-white" : "bg-white border-slate-300 text-slate-700 hover:bg-slate-50"
            }`}>
            {c.label}
          </button>
        ))}
      </div>
      {software === "other" && <p className="text-sm text-slate-700">{OTHER_SOFTWARE_TEXT}</p>}
      {software && UPLOAD_GUIDES[software] && <GuideSteps guide={UPLOAD_GUIDES[software]} large={large} />}
    </>
  );
}

export function DownloadGuide({ guideKey, large = false, showTitle = true }) {
  if (guideKey === "finance_unknown") return <SoftwarePicker large={large} />;
  const guide = UPLOAD_GUIDES[guideKey];
  return guide ? <GuideSteps guide={guide} large={large} showTitle={showTitle} /> : null;
}

export function hasDownloadGuide(guideKey) {
  return guideKey === "finance_unknown" || Boolean(UPLOAD_GUIDES[guideKey]);
}

// "איך מורידים?" opens the explanation in a large floating window — the screenshots are almost
// always needed, and small they are hard to read. Portaled to <body> (the page's glass card would
// trap a fixed window), and Esc closes only this window when it opens over another one.
function GuideWindow({ guideKey, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const titleId = useId();
  const title = UPLOAD_GUIDES[guideKey]?.title || "איך מורידים את פירוט ההוצאות?";
  return createPortal(
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/60 p-4" dir="rtl" onClick={onClose}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId}
        onKeyDown={e => { e.stopPropagation(); handleKeyDown(e); }}
        onClick={e => e.stopPropagation()}
        className="bg-white rounded-2xl shadow-2xl w-full max-w-4xl max-h-[92vh] flex flex-col">
        <div className="flex items-center justify-between gap-3 px-5 py-3 border-b border-slate-200">
          <h2 id={titleId} className="text-lg font-bold text-slate-800">{title}</h2>
          <button type="button" onClick={onClose}
            className="px-4 py-1.5 rounded-lg border border-slate-300 text-sm font-semibold text-slate-600 hover:bg-slate-50">
            סגירה
          </button>
        </div>
        <div className="overflow-y-auto px-5 py-4">
          <DownloadGuide guideKey={guideKey} large showTitle={false} />
        </div>
      </div>
    </div>,
    document.body,
  );
}

export default function HowToDownload({ guideKey }) {
  const [open, setOpen] = useState(false);
  if (!hasDownloadGuide(guideKey)) return null;
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-haspopup="dialog"
        className="text-xs font-semibold text-blue-700 hover:underline whitespace-nowrap">
        איך מורידים?
      </button>
      {open && <GuideWindow guideKey={guideKey} onClose={() => setOpen(false)} />}
    </>
  );
}
