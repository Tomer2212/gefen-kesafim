"""Descriptive "פרטי מוסד" fields: סוג חינוך, מעמד משפטי, שפת לימודים, שנת ייסוד.

Like schools.ministry_stage: the stored value IS the Hebrew string, and "אחר" carries free
text in the matching *_other_text column. Descriptive only — never drives logic.
Mirrored by frontend/src/constants/schoolProfileFields.js — keep in sync.
"""

OTHER = "אחר"

SELECT_FIELDS = {
    "education_type": ["רגיל", "מיוחד", OTHER],
    "legal_status": ["רשמי", "פטור", "מוכר שאינו רשמי", "תרבותי-ייחודי", OTHER],
    "teaching_language": ["עברית", "ערבית", "אנגלית", "יידיש", OTHER],
}

LABELS = {
    "education_type": "סוג חינוך",
    "legal_status": "מעמד משפטי",
    "teaching_language": "שפת לימודים",
    "founded_year": "שנת ייסוד",
}

FOUNDED_YEAR_MIN, FOUNDED_YEAR_MAX = 1000, 2999


def clean_select(field: str, value):
    """None/"" -> None; a listed value -> itself; anything else -> ValueError."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text not in SELECT_FIELDS[field]:
        raise ValueError(f"ערך לא תקין ב{LABELS[field]}")
    return text


def clean_founded_year(value):
    """None/"" -> None; exactly 4 digits starting with 1 or 2 -> int; else ValueError."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("שנת ייסוד צריכה להיות 4 ספרות, למשל 1985")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if not text:
        return None
    if not (len(text) == 4 and text.isdigit() and text[0] in "12"):
        raise ValueError("שנת ייסוד צריכה להיות 4 ספרות, למשל 1985")
    return int(text)
