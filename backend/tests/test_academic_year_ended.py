from datetime import date

from academic_years import has_academic_year_ended


def test_year_open_until_aug_31_then_ended():
    assert has_academic_year_ended("תשפ\"ז", date(2027, 8, 31)) is False
    assert has_academic_year_ended("תשפ\"ז", date(2027, 9, 1)) is True
    assert has_academic_year_ended("תשפ\"ו", date(2026, 11, 29)) is True
    assert has_academic_year_ended("תשפ\"ז", date(2026, 11, 29)) is False


def test_unknown_year_never_ended():
    assert has_academic_year_ended("תשצ\"ט", date(2099, 1, 1)) is False
