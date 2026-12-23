"""Report codes the system doesn't know (field case 2026-12-03, school 210641: code 170 was
dropped from the finance side only, so a row in both files showed as "in Gefen, not in
finance"). Rows of an unknown code are left out of the comparison on BOTH sides, the check
records them, and support is told. Offline."""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR.parent / ".env")

import unknown_report_codes  # noqa: E402
from logic.reconciler import reconcile, unknown_code_mask  # noqa: E402
from routers import analyze_router as ar  # noqa: E402
from zihuy_core import get_stage_from_json  # noqa: E402

TASHPAZ = 'תשפ"ז'
TASHPAV = 'תשפ"ו'


def _rows(*codes_and_keys):
    return pd.DataFrame([{"report_code": code, "ichud": key} for code, key in codes_and_keys])


def _keys(df):
    return sorted(df["ichud"])


def test_code_170_is_yesodi_beinayim_in_tashpaz_only():
    assert get_stage_from_json(170, TASHPAZ) == "חטיבת ביניים"
    assert get_stage_from_json(170, TASHPAV) is None


def test_code_149_is_yesodi_beinayim_in_both_years():
    # "עמלות אשראי" — reported in תשפ"ו too (schools 312520/313783), never an unknown code.
    assert get_stage_from_json(149, TASHPAV) == get_stage_from_json(149, TASHPAZ) == "חטיבת ביניים"
    gefen = _rows(("43", "a"), ("149", "fee"))
    fng, gnf, division, checked = reconcile(gefen, _rows(("43", "a"), ("149", "fee")), TASHPAV)
    assert fng.empty and gnf.empty and division == "beinayim" and checked == 2


def test_codes_145_178_182_186_are_yesodi_beinayim_in_both_years():
    # Reported in Gefen files though in no code file; the user checked them (2026-12-22).
    from logic.reconciler import _lists_for_year
    from zihuy_core import get_stage_junior_ambiguous
    for code in (145, 178, 182, 186):
        for year in (TASHPAV, TASHPAZ):
            tikkon_only, beinayim_only, shared = _lists_for_year(year)
            assert code in beinayim_only and code not in tikkon_only and code not in shared
            assert get_stage_from_json(code, year) == "חטיבת ביניים"
            assert get_stage_junior_ambiguous(code, year)
            fng, gnf, division, checked = reconcile(_rows(("43", "a"), (str(code), "b")),
                                                    _rows(("43", "a"), (str(code), "b")), year)
            assert fng.empty and gnf.empty and division == "beinayim" and checked == 2


def test_code_183_is_tikkon_in_both_years():
    # Reported in Gefen files though in no code file; the user checked it (2026-12-23).
    from logic.reconciler import _lists_for_year
    from zihuy_core import get_stage_junior_ambiguous
    for year in (TASHPAV, TASHPAZ):
        tikkon_only, beinayim_only, shared = _lists_for_year(year)
        assert 183 in tikkon_only and 183 not in beinayim_only and 183 not in shared
        assert get_stage_from_json(183, year) == "תיכון"
        assert not get_stage_junior_ambiguous(183, year)
        fng, gnf, division, checked = reconcile(_rows(("48", "a"), ("183", "b")),
                                                _rows(("48", "a"), ("183", "b")), year)
        assert fng.empty and gnf.empty and division == "tikkon" and checked == 2


def test_school_210641_case_no_invented_gap():
    gefen = _rows(("43", "a"), ("170", "b"))
    finance = _rows(("43", "a"), ("170", "b"))
    fng, gnf, division, checked = reconcile(gefen, finance, TASHPAZ)
    assert fng.empty and gnf.empty
    assert division == "beinayim" and checked == 2


def test_unknown_code_left_out_of_both_sides():
    gefen = _rows(("43", "a"), ("199", "g-only"), ("199", "both"))
    finance = _rows(("43", "a"), ("199", "both"), ("199", "f-only"))
    fng, gnf, division, checked = reconcile(gefen, finance, TASHPAZ)
    assert fng.empty and gnf.empty
    assert division == "beinayim"
    assert checked == 1  # the unknown-code finance rows are not "checked"


def test_unknown_code_left_out_when_both_divisions():
    # tikkon + beinayim codes in the Gefen file = no division filter; the unknown code used
    # to be compared there and is now left out the same way.
    gefen = _rows(("48", "t"), ("43", "b"))
    finance = _rows(("48", "t"), ("43", "b"), ("199", "x"))
    fng, gnf, division, checked = reconcile(gefen, finance, TASHPAZ)
    assert division == "both" and fng.empty and gnf.empty and checked == 2


def test_no_unknown_code_keeps_previous_results():
    gefen = _rows(("43", "a"), ("44", "g-only"))
    finance = _rows(("43", "a"), ("45", "f-only"), ("48", "tikkon-dropped"), ("", "no-code"))
    fng, gnf, division, checked = reconcile(gefen, finance, TASHPAZ)
    assert division == "beinayim"
    assert _keys(fng) == ["f-only", "no-code"]  # a row with no code is kept, as before
    assert _keys(gnf) == ["g-only"]
    assert checked == 3


def test_unknown_mask_reads_numbers_in_any_form():
    df = pd.DataFrame({"report_code": ["170", 199, 199.0, "43", "", None, "abc", float("nan")]})
    assert unknown_code_mask(df, TASHPAZ).tolist() == [False, True, True, False, False, False, False, False]
    assert unknown_code_mask(df, TASHPAV).tolist()[0] is True  # 170 is unknown in תשפ"ו


def test_unknown_codes_info_counts_and_description():
    gefen = pd.DataFrame([
        {"report_code": "199", "סוג מענה": "ניהול ותפעול - העסקת כח אדם", "ichud": "1"},
        {"report_code": "199", "סוג מענה": "ניהול ותפעול - העסקת כח אדם", "ichud": "2"},
        {"report_code": "43", "סוג מענה": "תכנית", "ichud": "3"},
    ])
    finance = pd.DataFrame([{"report_code": "199", "סעיף": "(199)הו ניהול", "ichud": "1"}])
    codes, finance_rows = ar._unknown_report_codes_info(gefen, finance, TASHPAZ)
    assert finance_rows == 1
    assert codes == [{"code": 199, "description": "ניהול ותפעול - העסקת כח אדם", "gefen_rows": 2, "finance_rows": 1}]
    assert ar._unknown_codes_fields([], 0) == {}
    assert ar._unknown_report_codes_info(gefen.iloc[2:], finance.iloc[0:0], TASHPAZ) == ([], 0)


def test_merge_unknown_codes_of_two_divisions():
    merged = ar._merge_unknown_codes([
        [{"code": 199, "description": "x", "gefen_rows": 1, "finance_rows": 0}],
        None,
        [{"code": 199, "description": "", "gefen_rows": 2, "finance_rows": 1}, {"code": 178, "description": "y", "gefen_rows": 1, "finance_rows": 0}],
    ])
    assert merged == [
        {"code": 178, "description": "y", "gefen_rows": 1, "finance_rows": 0},
        {"code": 199, "description": "x", "gefen_rows": 3, "finance_rows": 1},
    ]


def test_alert_failure_never_breaks_the_check(monkeypatch):
    def boom(**_kw):
        raise RuntimeError("smtp down")
    monkeypatch.setattr(unknown_report_codes, "alert", boom)
    ar._alert_unknown_codes_safely("run", [{"code": 199}], "u", "s", None, TASHPAZ, {})
    called = []
    monkeypatch.setattr(unknown_report_codes, "alert", lambda **kw: called.append(kw))
    ar._alert_unknown_codes_safely("run", [], "u", "s", None, TASHPAZ, {})
    assert called == []  # nothing to tell


class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.payload = db, table, {}, None

    def select(self, *_a):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def insert(self, payload):
        self.payload = payload
        return self

    def execute(self):
        class R:
            pass
        r = R()
        if self.payload is not None:
            self.db.inserted.setdefault(self.table, []).extend(self.payload)
            r.data = self.payload
            return r
        r.data = [row for row in self.db.rows.get(self.table, [])
                  if all(row.get(k) == v for k, v in self.filters.items())]
        return r


class _Db:
    def __init__(self):
        self.inserted = {}
        self.rows = {
            "schools": [{"id": "s1", "name": "210641 - אזורי דקלים", "symbol": "210641", "stage": "yesodi",
                         "ministry_stage": "יסודי בלבד", "ministry_stage_other_text": None, "org_id": "o1"}],
            "profiles": [{"id": "u1", "full_name": "דנה כהן", "email": "d@x", "is_superadmin": False},
                         {"id": "admin", "full_name": "A", "email": "a@x", "is_superadmin": True}],
            "organizations": [{"id": "o1", "name": "גפני שלו"}],
        }

    def table(self, name):
        return _Q(self, name)


def test_alert_bell_and_email_same_wording(monkeypatch):
    db = _Db()
    monkeypatch.setattr(unknown_report_codes, "get_admin_client", lambda: db)
    monkeypatch.setattr(unknown_report_codes.gefen_accounts, "resolve_year_accounts",
                        lambda *_a, **_k: [{"id": "acc1", "division_type": "yesodi", "covers": ["yesodi"]}])
    sent = []
    import routers.signup_router as signup
    monkeypatch.setattr(signup, "_send_simple_email", lambda to, subject, html, raise_errors=False: sent.append((to, subject, html)))
    when = datetime(2026, 12, 3, 10, 25, tzinfo=ZoneInfo("Asia/Jerusalem"))
    unknown_report_codes.alert(
        run_id="r1", codes=[{"code": 199, "description": "ניהול", "gefen_rows": 1, "finance_rows": 1}],
        user_id="u1", school_id="s1", gefen_account_id="acc1", academic_year=TASHPAZ,
        summary={"division": "beinayim", "gefen_files": [{"filename": "doch.xlsx"}]}, checked_at=when,
    )
    message = "זוהה קוד דיווח לא מוכר 199 בבדיקה שערך המשתמש דנה כהן מארגון גפני שלו על בית הספר 210641 - אזורי דקלים ב-03/12/26 בשעה 10:25"
    [notif] = db.inserted["notifications"]
    assert notif["recipient_id"] == "admin" and notif["type"] == "unknown_report_code"
    assert notif["data"]["title"].startswith(message)
    assert "שלב המוסד: יסודי" in notif["data"]["title"] and "חשבונות במערכת גפן: יסודי" in notif["data"]["title"]
    [(to, subject, body)] = sent
    assert to == "support@gefenai.co.il" and message in subject and message in body
    assert "יסודי / חטיבת ביניים" in body  # the division the other codes point to


def test_background_check_notification_tells_unknown_codes():
    # A background (meeting / file-request) check shows no popup — its notification must say it.
    codes = [{"code": 199, "description": "x", "gefen_rows": 1, "finance_rows": 0}]
    saved = {"status": "done", "saved_log_id": "l1", "summary": {"unknown_report_codes": codes}}
    assert ar._summarize_meeting_check(saved, []) == {"outcome": "success", "unknown_report_codes": codes}
    parent = {"status": "done", "split_divisions": True}
    other = {"status": "done", "saved_log_id": "l2", "summary": {}}
    assert ar._summarize_meeting_check(parent, [saved, other])["unknown_report_codes"] == codes
