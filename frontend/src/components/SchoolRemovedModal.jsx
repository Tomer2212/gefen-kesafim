import { useFocusTrap } from "../hooks/useFocusTrap";

// Shown after deleting client school(s). A school in the national directory goes back to it
// (meetings and details kept, still open to everyone); only one the directory doesn't know goes
// to the recycle bin (server: schools_router._soft_delete_school).
export default function SchoolRemovedModal({ schoolName, directoryCount = 0, recycleCount = 0, onClose }) {
  const { ref, handleKeyDown } = useFocusTrap(onClose);
  const total = directoryCount + recycleCount;
  const single = total === 1;
  const subject = (n, verbOne, verbMany) => (single && schoolName
    ? <>בית הספר <span className="font-semibold">{schoolName}</span> {verbOne}</>
    : n === 1 ? `בית ספר אחד ${verbOne}` : `${n} בתי ספר ${verbMany}`);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm" role="dialog" aria-modal="true" aria-labelledby="school-removed-title">
      <div ref={ref} onKeyDown={handleKeyDown} className="bg-white rounded-2xl shadow-2xl w-full max-w-md mx-4 p-6 flex flex-col gap-4 text-right" dir="rtl">
        <h2 id="school-removed-title" className="text-lg font-bold text-slate-900">
          {single ? "בית הספר הוסר מרשימת הלקוחות" : "בתי הספר הוסרו מרשימת הלקוחות"}
        </h2>
        {directoryCount > 0 && (
          <div className="text-sm text-slate-700 leading-relaxed flex flex-col gap-1">
            <p>{subject(directoryCount, "הוחזר למאגר בתי הספר.", "הוחזרו למאגר בתי הספר.")}</p>
            <p>כל הפגישות והנתונים נשמרו, וכל משתמשי הארגון יכולים להמשיך לפתוח את הכרטיס מתוך <span className="font-medium">מאגר בתי ספר</span>.</p>
            <p>כדי להחזיר לרשימת הלקוחות: פותחים את הכרטיס מהמאגר ולוחצים "הוסף לרשימת הלקוחות".</p>
          </div>
        )}
        {recycleCount > 0 && (
          <div className="text-sm text-slate-700 leading-relaxed flex flex-col gap-1">
            <p>{subject(recycleCount, "אינו נמצא במאגר בתי הספר, ולכן הועבר לסל המחזור.", "אינם נמצאים במאגר בתי הספר, ולכן הועברו לסל המחזור.")}</p>
            <p>הנתונים נשמרו. בעלי הארגון יכולים לשחזר בכל עת דרך <span className="font-medium">ניהול ← בתי ספר ← סל מחזור</span>.</p>
          </div>
        )}
        <div className="flex justify-end pt-1">
          <button onClick={onClose} autoFocus
            className="px-6 py-2 rounded-xl text-sm font-semibold bg-emerald-100 text-emerald-800 hover:bg-emerald-200 transition-colors">
            אישור
          </button>
        </div>
      </div>
    </div>
  );
}
