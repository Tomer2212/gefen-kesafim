// "שכבות לימוד" (schools.grade_levels) — stored as these labels, in this order. "גן" and
// יג/יד exist for schools with a kindergarten / grades beyond יב (technological colleges).
// Mirrors backend/school_directory.py GRADE_ORDER — keep in sync.
export const GRADE_ORDER = ["גן", "א", "ב", "ג", "ד", "ה", "ו", "ז", "ח", "ט", "י", "יא", "יב", "יג", "יד"];

export const GRADE_LEVEL_OPTIONS = GRADE_ORDER.map(label => ({ value: label, label }));
