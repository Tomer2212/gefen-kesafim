// "למה?" under a line of "שעות ליועצים" (stage 3ב-2ב): what changed since the last daily check
// in which the advisor had enough time (backend/round_capacity_why.py — data only, worded here).
// A private calendar event never has a title (the server drops it).

const WEEKDAYS = ["א'", "ב'", "ג'", "ד'", "ה'", "ו'", "ש'"];
const hoursOf = m => {
  const h = Math.round((Math.abs(m) / 60) * 10) / 10;
  return h === 1 ? "שעה אחת" : `${h} שעות`;
};
function dayText(iso) {
  if (!iso) return "";
  const d = new Date(`${iso}T12:00:00`);
  return `${WEEKDAYS[d.getDay()]} ${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")}`;
}
const dateText = iso => (iso ? new Date(iso).toLocaleDateString("he-IL") : "");
const minText = m => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

function eventText(e, verb) {
  const span = `⁦${e.from}–${e.to}⁩`; // isolated: reads left to right inside Hebrew
  if (e.ours) return `${verb.ours} ${e.title ? `פגישה עם ${e.title}` : "פגישה במערכת"}, ${span}`;
  if (e.private) return `${verb.other} אירוע פרטי, ${span}`;
  return `${verb.other} "${e.title || "ללא כותרת"}", ${span}`;
}
const VERBS = {
  added: { ours: "נקבעה", other: "נוסף ביומן:" },
  removed: { ours: "בוטלה", other: "נמחק מהיומן:" },
  moved_in: { ours: "הוזזה לכאן", other: "הוזז לכאן מיום אחר:" },
  moved_out: { ours: "הוזזה מכאן", other: "הוזז מכאן ליום אחר:" },
};

function itemText(i) {
  switch (i.kind) {
    case "calendar":
      return null; // its own block (events listed)
    case "passed":
      return i.days > 0
        ? `עברו ${i.days === 1 ? "יום עבודה אחד" : `${i.days} ימי עבודה`} בלי שנקבעו בהם פגישות, ובהם ${hoursOf(i.minutes)} פנויות שלא נוצלו.`
        : `הזמן שכבר עבר היום: ${hoursOf(i.minutes)} שלא נוצלו.`;
    case "blocked":
      return `${dayText(i.day)}: נוסף תאריך חסום (${hoursOf(i.minutes)}).`;
    case "field_day":
      return `${dayText(i.day)}: נקבע יום שטח, ולכן אין בו פגישות מרחוק (${hoursOf(i.minutes)}).`;
    case "work_hours":
      return `${dayText(i.day)}: שעות העבודה השתנו — ${i.hours ? `עכשיו ⁦${minText(i.hours[0])}–${minText(i.hours[1])}⁩` : "עכשיו לא עובדים ביום הזה"} (${hoursOf(i.minutes)}).`;
    case "booked":
      return `בינתיים נקבעו ${i.count === 1 ? "פגישה אחת" : `${i.count} פגישות`} של הסבב${i.schools?.length ? ` (${i.schools.join(", ")})` : ""} — הן תופסות זמן ביומן ומורידות מהשעות המבוקשות באותה מידה, ולכן לא משנות את התמונה.`;
    case "other":
      return `שינויים קטנים נוספים ביומן (${hoursOf(i.minutes)}).`;
    case "cancelled":
      return `בוטלה או הוזזה הפגישה עם ${i.school || "בית ספר"} מ־${dateText(i.date)}, ולכן צריך לקבוע אותה שוב.`;
    case "round_demand":
      return i.minutes < 0
        ? `בתי הספר בסבב צריכים עוד ${hoursOf(i.minutes)} פגישות${i.cancelled ? " (כולל הפגישות שבוטלו)" : ""}.`
        : `בתי הספר בסבב צריכים ${hoursOf(i.minutes)} פחות (פגישות שנקבעו).`;
    case "self_demand":
      return i.minutes < 0 ? `נוספו ${hoursOf(i.minutes)} של פגישות שהיועץ קובע לעצמו.` : `ירדו ${hoursOf(i.minutes)} של פגישות שהיועץ קובע לעצמו.`;
    case "other_requests":
      return i.minutes < 0 ? `נוספו ${hoursOf(i.minutes)} של בקשות פתוחות ממשימות אחרות באותו חודש.` : `ירדו ${hoursOf(i.minutes)} של בקשות פתוחות ממשימות אחרות.`;
    case "travel":
      return i.minutes < 0 ? `נוסף זמן נסיעה בין הפגישות בימי השטח (${hoursOf(i.minutes)}).` : `ירד זמן הנסיעה בין הפגישות בימי השטח (${hoursOf(i.minutes)}).`;
    case "field_day_removed":
      return `${dayText(i.day)}: נמחק יום שטח (${hoursOf(i.minutes)}).`;
    case "field_day_added":
      return `${dayText(i.day)}: נוסף יום שטח (${hoursOf(i.minutes)}).`;
    case "field_day_hours":
      return `${dayText(i.day)}: השעות של יום השטח השתנו (${i.minutes < 0 ? "-" : "+"}${hoursOf(i.minutes)}).`;
    default:
      return null;
  }
}

function adviceFor(top, name) {
  switch (top?.kind) {
    case "calendar":
      return `אפשר לבדוק עם ${name} אם האירועים החדשים ביומן הכרחיים, או להעביר חלק מהפגישות לחודש אחר.`;
    case "passed":
      return "בתי ספר עוד לא קבעו והזמן עובר — כדאי לשלוח תזכורת לבתי הספר שעוד לא קבעו.";
    case "cancelled":
    case "round_demand":
      return "פגישות חזרו לרשימה — אפשר לפנות זמן ביומן, או להעביר חלק מהפגישות לחודש אחר.";
    case "other_requests":
      return `משימות אחרות מבקשות מ${name} זמן באותו חודש — אפשר לדחות אחת מהן.`;
    case "blocked":
    case "work_hours":
    case "field_day":
      return "אם השינוי לא נחוץ, אפשר לבטל אותו (תאריכים חסומים, שעות עבודה או ימי שטח).";
    case "field_day_removed":
    case "field_day_hours":
    case "travel":
      return "אפשר להוסיף יום שטח או שעות, או לקצר את זמן הנסיעה, ב\"עריכת ימי השטח\".";
    default:
      return null;
  }
}

const isLoss = i => (i.minutes ?? -1) < 0;

export default function CapacityWhy({ why, name }) {
  if (!why) return null;
  if (why.first) {
    return (
      <div className="text-sm text-slate-800 flex flex-col gap-1">
        <p>
          {why.status === "risk"
            ? `כבר בבדיקה הראשונה של הסבב היומן של ${name} היה כמעט מלא — אין בדיקה קודמת להשוות אליה.`
            : `כבר בבדיקה הראשונה של הסבב לא היה ל${name} מספיק זמן — אין בדיקה קודמת להשוות אליה.`}
        </p>
        {why.busy_min > 0 && <p>ביומן יש {hoursOf(why.busy_min)} של אירועים בחודש הזה, בימים שבהם אפשר לקבוע.</p>}
      </div>
    );
  }
  const losses = why.items.filter(isLoss);
  const gains = why.items.filter(i => (i.minutes ?? 0) > 0);
  const neutral = why.items.filter(i => i.minutes === 0); // meetings booked meanwhile — no effect
  const supply = why.supply_delta_min || 0;
  const demand = why.demand_delta_min || 0;
  const advice = adviceFor(losses[0], name);
  const renderItem = (i, idx) => (
    i.kind === "calendar" ? (
      <li key={idx}>
        <b>{dayText(i.day)}</b> ({i.minutes < 0 ? "-" : "+"}{hoursOf(i.minutes)}):
        <ul className="list-disc pr-5">
          {["added", "moved_in", "removed", "moved_out"].flatMap(k => (i[k] || []).map((e, j) => (
            <li key={`${k}${j}`}>{eventText(e, VERBS[k])}</li>
          )))}
        </ul>
      </li>
    ) : <li key={idx}>{itemText(i)}</li>
  );
  return (
    <div className="text-sm text-slate-800 flex flex-col gap-1.5">
      <p>
        מאז {dateText(why.since)} (הבדיקה האחרונה שבה היה מספיק זמן):{" "}
        {supply < 0 ? `הזמן הפנוי ירד ב־${hoursOf(supply)}` : supply > 0 ? `הזמן הפנוי עלה ב־${hoursOf(supply)}` : "הזמן הפנוי לא השתנה"}
        {", "}
        {demand > 0 ? `והשעות המבוקשות עלו ב־${hoursOf(demand)}.` : demand < 0 ? `והשעות המבוקשות ירדו ב־${hoursOf(demand)}.` : "והשעות המבוקשות לא השתנו."}
      </p>
      {losses.length > 0 && <ul className="list-disc pr-5 flex flex-col gap-0.5">{losses.map(renderItem)}</ul>}
      {gains.length > 0 && (
        <>
          <p className="text-slate-600">שינויים שפינו זמן:</p>
          <ul className="list-disc pr-5 text-slate-600 flex flex-col gap-0.5">{gains.map(renderItem)}</ul>
        </>
      )}
      {neutral.map((i, idx) => <p key={`n${idx}`} className="text-slate-600">{itemText(i)}</p>)}
      {advice && <p className="font-medium">מה אפשר לעשות: {advice}</p>}
    </div>
  );
}
