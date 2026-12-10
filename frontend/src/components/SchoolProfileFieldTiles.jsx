// The "פרטי מוסד" edit tiles for סוג חינוך / מעמד משפטי / שפת לימודים / שנת ייסוד — shared by
// the school card (SchoolPage), AddSchoolPage and the admin add/edit modal, each with its own
// tile classes. `form` holds the values as strings ("" = unset); "אחר" opens a free-text box.
import {
  FOUNDED_YEAR_ERROR, FOUNDED_YEAR_LABEL, PROFILE_OTHER, PROFILE_SELECT_FIELDS,
  foundedYearInput, isValidFoundedYear,
} from "../constants/schoolProfileFields";

export default function SchoolProfileFieldTiles({
  form, setForm, idPrefix, tileCls, labelCls,
  fieldCls = () => "input-field text-sm", showErrors = false,
}) {
  const yearInvalid = !isValidFoundedYear(form.founded_year);
  const yearId = `${idPrefix}-founded-year`;
  return (
    <>
      {PROFILE_SELECT_FIELDS.map(({ key, label, values }) => {
        const id = `${idPrefix}-${key.replace(/_/g, "-")}`;
        const otherKey = `${key}_other_text`;
        return (
          <div key={key} className={tileCls}>
            <label htmlFor={id} className={`${labelCls} block`}>{label}</label>
            <select id={id} className={fieldCls(false, !form[key])} value={form[key] || ""}
              onChange={e => {
                const v = e.target.value;
                // Free text only belongs to "אחר" ("" not null — update_school drops None).
                setForm(p => ({ ...p, [key]: v, ...(v !== PROFILE_OTHER && { [otherKey]: "" }) }));
              }}>
              <option value="">בחר</option>
              {values.map(v => <option key={v} value={v}>{v}</option>)}
            </select>
            {form[key] === PROFILE_OTHER && (
              <input
                type="text"
                aria-label={`${label} - אחר, פירוט`}
                placeholder="פירוט (לא חובה)"
                value={form[otherKey] || ""}
                onChange={e => setForm(p => ({ ...p, [otherKey]: e.target.value }))}
                className={`${fieldCls(false, false)} mt-1`}
                autoComplete="off"
              />
            )}
          </div>
        );
      })}

      <div className={tileCls}>
        <label htmlFor={yearId} className={`${labelCls} block`}>{FOUNDED_YEAR_LABEL}</label>
        <input id={yearId} className={fieldCls(showErrors && yearInvalid, !form.founded_year)}
          value={form.founded_year ?? ""} placeholder="למשל 1985"
          onChange={e => setForm(p => ({ ...p, founded_year: foundedYearInput(e.target.value) }))}
          inputMode="numeric" maxLength={4} autoComplete="off"
          aria-invalid={showErrors && yearInvalid} aria-describedby={showErrors && yearInvalid ? `${yearId}-error` : undefined} />
        {showErrors && yearInvalid && (
          <span id={`${yearId}-error`} className="text-xs text-red-500 block mt-0.5" role="alert">{FOUNDED_YEAR_ERROR}</span>
        )}
      </div>
    </>
  );
}
