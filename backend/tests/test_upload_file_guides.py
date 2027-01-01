"""File requests to a school: names ("קובץ אקסל ..."), the download hint of each file, one
Kesafim2000 file per budget, and "אין הוצאות בתקציב זה". Fully offline: Supabase is faked."""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_upload_logic as logic  # noqa: E402
from routers import meeting_upload_router  # noqa: E402

YEAR = 'תשפ"ז'


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table_name, self.op = db, table, "select"

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def upsert(self, row, **_k):
        self.op = "upsert"
        self.db.written.append(("upsert", self.table_name, row))
        return self

    def delete(self):
        self.op = "delete"
        self.db.written.append(("delete", self.table_name, None))
        return self

    def execute(self):
        return _Result(self.db.rows.get(self.table_name, []) if self.op == "select" else [])


class _FakeDB:
    def __init__(self, rows=None):
        self.rows, self.written = rows or {}, []

    def table(self, name):
        return _Query(self, name)


def _school(fs="kesafim2000", stage="yesodi"):
    return {"id": "s1", "name": "לדוגמא", "stage": stage, "finance_software": fs}


def _db(fs="kesafim2000", budgets=("גפן", "תקומה", "תנופה")):
    return _FakeDB({
        "gefen_accounts": [{"division_type": "yesodi", "finance_software": fs}],
        "check_metrics": [{"division_type": "yesodi", "budget_name": b} for b in budgets],
    })


def _kesafim(budgets=None):
    return {"identified_type": "kesafim2000", "division_type": None, "budgets": budgets}


def _finance_item(checklist, budget):
    return next(i for i in checklist["items"] if i["kind"] == "finance" and i.get("budget_name") == budget)


def _finance(comparison):
    return {i["budget_name"]: i["received"] for i in comparison["items"] if i["kind"] == "finance"}


# ---------------------------------------------------------------------------
# Kesafim2000: one file per budget
# ---------------------------------------------------------------------------

def test_kesafim_gets_one_item_per_budget():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    finance = [i for i in checklist["items"] if i["kind"] == "finance"]
    assert [i["budget_name"] for i in finance] == ["גפן", "תנופה", "תקומה"]
    assert finance[0]["label"] == "קובץ אקסל פירוט הוצאות גפן מתוכנת הכספים (כספים2000)"


def test_one_kesafim_file_does_not_finish_three_budgets():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    comparison = logic.compute_upload_comparison(checklist, [_kesafim(["גפן"])])
    assert _finance(comparison) == {"גפן": True, "תנופה": False, "תקומה": False}
    assert comparison["all_received"] is False


def test_a_file_whose_budget_is_unknown_stands_for_one_budget_only():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    comparison = logic.compute_upload_comparison(checklist, [_kesafim(None), _kesafim(["תקומה"])])
    assert _finance(comparison) == {"גפן": True, "תנופה": False, "תקומה": True}


def test_other_software_stays_one_file():
    checklist = logic.build_upload_checklist(_db("payscool"), _school("payscool"), YEAR)
    finance = [i for i in checklist["items"] if i["kind"] == "finance"]
    assert len(finance) == 1 and finance[0]["budget_name"] is None
    assert finance[0]["label"] == "קובץ אקסל פירוט הוצאות מתוכנת הכספים (פייסקול)"
    comparison = logic.compute_upload_comparison(checklist, [{"identified_type": "payscool", "division_type": None}])
    assert _finance(comparison) == {None: True}


def test_reusable_file_is_never_another_budgets():
    item = {"kind": "finance", "finance_software": "kesafim2000", "division_type": "beinayim", "budget_name": "תקומה"}
    other = {"identified_type": "kesafim2000", "budgets": ["גפן"]}
    unknown = {"identified_type": "kesafim2000", "budgets": []}
    assert logic.reusable_finance_file(item, [other]) is None
    assert logic.reusable_finance_file(item, [other, unknown]) is unknown


# ---------------------------------------------------------------------------
# "אין הוצאות בתקציב זה"
# ---------------------------------------------------------------------------

def test_no_expenses_mark_closes_that_budget_only():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    takuma = _finance_item(checklist, "תקומה")
    comparison = logic.compute_upload_comparison(checklist, [_kesafim(["גפן"])], {logic.item_key(takuma)})
    assert _finance(comparison) == {"גפן": True, "תנופה": False, "תקומה": True}
    assert _finance_item(comparison, "תקומה")["no_expenses"] is True


def test_a_marked_budget_does_not_take_an_unknown_file():
    # The unknown file must go to the still-open budget, not to the one marked "no expenses".
    checklist = logic.build_upload_checklist(_db(budgets=("גפן", "תקומה")), _school(), YEAR)
    gefen = _finance_item(checklist, "גפן")
    comparison = logic.compute_upload_comparison(checklist, [_kesafim([])], {logic.item_key(gefen)})
    assert _finance(comparison) == {"גפן": True, "תקומה": True}


def test_a_file_that_arrives_anyway_wins_over_the_mark():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    takuma = _finance_item(checklist, "תקומה")
    comparison = logic.compute_upload_comparison(checklist, [_kesafim(["תקומה"])], {logic.item_key(takuma)})
    item = _finance_item(comparison, "תקומה")
    assert item["received"] is True and item["no_expenses"] is False


def test_only_a_kesafim_budget_item_can_be_marked():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    markable = [i["kind"] for i in checklist["items"] if logic.can_mark_no_expenses(i)]
    assert markable == ["finance", "finance", "finance"]
    planning = checklist["items"][0]
    comparison = logic.compute_upload_comparison(checklist, [], {logic.item_key(planning)})
    assert comparison["items"][0]["received"] is False


def test_marking_rejects_a_key_outside_the_links_list():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    db = _FakeDB()
    body = meeting_upload_router.NoExpensesIn(academic_year=YEAR, item_key="finance|kesafim2000||דוקאטי")
    with pytest.raises(HTTPException) as exc:
        meeting_upload_router.set_no_expenses(db, "meeting", "m1", YEAR, checklist["items"], body, "t1")
    assert exc.value.status_code == 400 and db.written == []


def test_marking_and_unmarking_write_the_table():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    key = logic.item_key(_finance_item(checklist, "גפן"))
    db = _FakeDB()
    meeting_upload_router.set_no_expenses(db, "meeting", "m1", YEAR, checklist["items"],
                                          meeting_upload_router.NoExpensesIn(academic_year=YEAR, item_key=key), "t1")
    meeting_upload_router.set_no_expenses(db, "meeting", "m1", YEAR, checklist["items"],
                                          meeting_upload_router.NoExpensesIn(academic_year=YEAR, item_key=key, marked=False), "t1")
    assert [(op, table) for op, table, _row in db.written] == [("upsert", "upload_no_expenses"), ("delete", "upload_no_expenses")]
    assert db.written[0][2]["item_key"] == key and db.written[0][2]["source"] == "meeting"


# ---------------------------------------------------------------------------
# What the school is told
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fs,guide,words", [
    ("kesafim2000", "kesafim2000", "לכל סוג תקציב"),
    ("payscool", "payscool", '"קבץ לפי סוג תקציב"'),
    ("schoolcash", "schoolcash", "לפי סוג תקציב"),
    (None, "finance_unknown", "לפי סוג תקציב"),
])
def test_each_software_gets_its_own_explanation(fs, guide, words):
    guidance = logic.item_guidance({"kind": "finance", "finance_software": fs})
    assert guidance["guide"] == guide and words in guidance["hint"]


def test_planning_file_is_downloaded_once_and_per_division_only_when_shared():
    assert logic.item_guidance({"kind": "tikhnun"})["hint"] == "מורידים פעם אחת בלבד, גם אם יש כמה תקציבים"
    assert "לכל חטיבה" in logic.item_guidance({"kind": "tikhnun"}, multi_division=True)["hint"]
    assert "לכל חטיבה" not in logic.item_guidance({"kind": "tikhnun", "division_type": "tikkon"}, multi_division=True)["hint"]


def test_generic_list_names_all_divisions_only_at_a_school_that_has_several():
    single = logic.build_upload_checklist(_FakeDB({"gefen_accounts": [{"division_type": "yesodi"}]}), _school(), YEAR)
    assert single["items"][0]["label"] == "קובץ אקסל תכנון תקציב"
    six = _FakeDB({"gefen_accounts": [{"division_type": "tikkon"}, {"division_type": "beinayim"}]})
    assert logic.build_upload_checklist(six, _school(stage="sheshshnati"), YEAR)["items"][0]["label"] == "קובץ אקסל תכנון תקציב (כלל החטיבות)"


def test_email_joins_one_files_budgets_into_one_line():
    checklist = logic.build_upload_checklist(_db(), _school(), YEAR)
    lines = logic.email_lines(checklist["items"])
    assert lines == [
        ("קובץ אקסל תכנון תקציב", "מורידים פעם אחת בלבד, גם אם יש כמה תקציבים"),
        ("קובץ אקסל דיווח ביצוע גפן, תנופה, תקומה", "קובץ נפרד לכל תקציב"),
        ("קובץ אקסל פירוט הוצאות גפן, תנופה, תקומה מתוכנת הכספים (כספים2000)", "קובץ נפרד לכל סוג תקציב"),
    ]


def test_one_budget_is_not_told_about_separate_files():
    checklist = logic.build_upload_checklist(_db(budgets=("גפן",)), _school(), YEAR)
    lines = dict(logic.email_lines(checklist["items"]))
    assert lines["קובץ אקסל דיווח ביצוע גפן"] is None
    assert lines["קובץ אקסל פירוט הוצאות גפן מתוכנת הכספים (כספים2000)"] == "מסננים לפי סוג התקציב לפני ההורדה"
    rows = logic.public_items(logic.compute_upload_comparison(checklist, []))
    assert [r["hint"] for r in rows if r["guide"] == "gefen"] == [None]


def test_email_lines_of_an_old_saved_list_still_work():
    # A check file request saved before this change has no label_template.
    lines = logic.email_lines([{"label": "תכנון", "kind": "tikhnun"}, {"label": "דיווח ביצוע גפן", "kind": "gefen", "budget_name": "גפן"}])
    assert [label for label, _hint in lines] == ["תכנון", "דיווח ביצוע גפן"]


def test_email_list_escapes_names():
    html = logic.files_list_email_html([("<b>x</b>", "a & b")])
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "a &amp; b" in html


def test_upload_page_rows_carry_their_explanation():
    checklist = logic.build_upload_checklist(_db("payscool"), _school("payscool"), YEAR)
    rows = logic.public_items(logic.compute_upload_comparison(checklist, []))
    finance = next(r for r in rows if r["guide"] == "payscool")
    assert finance["can_mark_no_expenses"] is False and finance["received"] is False and finance["hint"]


def test_public_items_carry_grouping_fields():
    """The upload page groups rows by kind and names each row by budget / division — read from
    the item's own label, so an older saved request shows what its name always said."""
    items = [
        {"kind": "gefen", "label": "קובץ אקסל דיווח ביצוע גפן - חטיבת ביניים", "division_type": "beinayim",
         "budget_name": "גפן", "label_template": "קובץ אקסל דיווח ביצוע {budget} - חטיבת ביניים", "received": False},
        {"kind": "tikhnun", "label": "קובץ אקסל תכנון תקציב (כלל החטיבות)", "division_type": None, "received": False},
        {"kind": "finance", "label": "קובץ אקסל פירוט הוצאות מתוכנת הכספים", "division_type": None,
         "finance_software": "other", "received": False},
        {"kind": "tikhnun", "label": "קובץ תכנון תקציב", "division_type": "beinayim", "received": False},
    ]
    out = logic.public_items({"items": items}, multi_division=True)
    assert [(o["kind"], o["budget_name"], o["division_label"]) for o in out] == [
        ("gefen", "גפן", "חטיבת ביניים"),
        ("tikhnun", None, "כלל החטיבות"),
        ("finance", None, None),
        ("tikhnun", None, None),
    ]
    assert out[2]["finance_software"] is None
