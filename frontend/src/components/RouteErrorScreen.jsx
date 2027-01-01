import { useEffect, useRef, useState } from "react";
import { useRouteError } from "react-router-dom";
import { reportCrash, markPopupShown } from "../lib/errorReporter";
import ErrorReportPopup from "./ErrorReportPopup";

// Router-level fallback for a render error, instead of React Router's raw developer screen.
// The crash is reported to support at once (lib/errorReporter.js); the "ספר לנו מה קרה" window
// opens by itself unless the user turned it off — then it stays a link here.
export default function RouteErrorScreen() {
  const error = useRouteError();
  const [reportId, setReportId] = useState(null);
  const [popupOpen, setPopupOpen] = useState(false);
  const reportedRef = useRef(false);

  useEffect(() => {
    console.error("[route error]", error);
    if (reportedRef.current) return;
    reportedRef.current = true;
    reportCrash(error).then((res) => {
      if (!res?.report_id) return;
      setReportId(res.report_id);
      if (res.show_popup) {
        markPopupShown();
        setPopupOpen(true);
      }
    });
  }, [error]);

  return (
    <div dir="rtl" className="min-h-screen flex items-center justify-center bg-scene p-4">
      <div role="alert" className="max-w-md w-full rounded-2xl bg-white shadow p-6 text-center space-y-4">
        <h1 className="text-lg font-semibold text-slate-800">משהו השתבש בטעינת העמוד</h1>
        <p className="text-sm text-slate-600">
          ייתכן שהמערכת עודכנה בזמן שהעמוד היה פתוח. רענון העמוד יטען את הגרסה העדכנית.
          {reportId && " צוות התמיכה כבר קיבל את פרטי התקלה."}
        </p>
        <button type="button" onClick={() => window.location.reload()}
                className="rounded-lg bg-blue-600 text-white font-semibold px-4 py-2 hover:bg-blue-700">
          רענן את העמוד
        </button>
        {reportId && !popupOpen && (
          <div>
            <button type="button" onClick={() => setPopupOpen(true)} className="text-sm text-blue-700 underline">
              ספר/י לנו מה קרה
            </button>
          </div>
        )}
      </div>
      {popupOpen && reportId && <ErrorReportPopup reportId={reportId} onClose={() => setPopupOpen(false)} />}
    </div>
  );
}
