"""The descriptive "פרטי מוסד" fields: סוג חינוך, מעמד משפטי, שפת לימודים, שנת ייסוד."""
import pytest

import school_profile_fields as spf
from routers.schools_router import SchoolIn, _clean_profile_changes


@pytest.mark.parametrize("value, expected", [("1985", 1985), (2024, 2024), (1900.0, 1900), ("", None), (None, None)])
def test_founded_year_accepted(value, expected):
    assert SchoolIn(name="x", founded_year=value).founded_year == expected


@pytest.mark.parametrize("value", ["985", "12345", "3000", "0999", "19a5", 1985.5, True])
def test_founded_year_rejected(value):
    with pytest.raises(ValueError):
        SchoolIn(name="x", founded_year=value)


def test_select_fields_only_listed_values():
    school = SchoolIn(name="x", education_type="מיוחד", legal_status="מוכר שאינו רשמי", teaching_language=" יידיש ")
    assert (school.education_type, school.legal_status, school.teaching_language) == ("מיוחד", "מוכר שאינו רשמי", "יידיש")
    assert SchoolIn(name="x", legal_status="").legal_status is None
    with pytest.raises(ValueError):
        SchoolIn(name="x", teaching_language="צרפתית")


def test_other_is_last_in_every_list():
    for options in spf.SELECT_FIELDS.values():
        assert options[-1] == spf.OTHER


def test_raw_changes_cleaned_like_the_model():
    changes = {"founded_year": "1985", "legal_status": "", "legal_status_other_text": "  ", "name": "x"}
    _clean_profile_changes(changes)
    assert changes == {"founded_year": 1985, "legal_status": None, "legal_status_other_text": None, "name": "x"}
    with pytest.raises(ValueError):
        _clean_profile_changes({"founded_year": "85"})
