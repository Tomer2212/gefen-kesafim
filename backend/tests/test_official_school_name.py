"""What a school sees is its official directory name, never the org's internal nickname
(school_directory.official_names): emails / {school_name}, calendar invites, public link pages.

Fully offline: a tiny in-memory Supabase fake.
"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import school_directory  # noqa: E402
from routers import schools_router, tasks_router  # noqa: E402

ORG = "org-a"
OTHER = "org-b"


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        return _Query([r for r in self.rows if r.get(col) == val])

    def neq(self, col, val):
        return _Query([r for r in self.rows if r.get(col) != val])

    def in_(self, col, vals):
        vals = set(vals)
        return _Query([r for r in self.rows if r.get(col) in vals])

    def execute(self):
        return _Result([dict(r) for r in self.rows])


class _FakeDb:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return _Query(self.tables.get(name, []))


def _db():
    return _FakeDb({
        "schools": [
            {"id": "linked", "org_id": ORG, "name": "614347 - 1/1 - קול אליהו", "symbol": "614347",
             "client_type": "school", "status": "active", "city": "ירושלים"},
            {"id": "by_symbol", "org_id": ORG, "name": "אולפנת צביה עפולה", "symbol": "244228",
             "client_type": "school", "status": "active"},
            {"id": "dup1", "org_id": ORG, "name": "הרצוג גזר", "symbol": "160432", "client_type": "school", "status": "active"},
            {"id": "dup2", "org_id": ORG, "name": "בית שמש ברנקו", "symbol": "160432", "client_type": "school", "status": "active"},
            {"id": "taken", "org_id": ORG, "name": "כינוי", "symbol": "555555", "client_type": "school", "status": "active"},
            {"id": "taker", "org_id": ORG, "name": "בעל הקישור", "symbol": "", "client_type": "school", "status": "active"},
            {"id": "unknown", "org_id": ORG, "name": "לדוגמא", "symbol": "111111", "client_type": "school", "status": "active"},
            {"id": "district", "org_id": ORG, "name": "מחוז דרום", "symbol": None, "client_type": "district", "status": "entity"},
            {"id": "foreign", "org_id": OTHER, "name": "של ארגון אחר", "symbol": "777777", "client_type": "school", "status": "active"},
        ],
        "school_directory_links": [
            {"org_id": ORG, "school_id": "linked", "directory_id": "d1"},
            {"org_id": ORG, "school_id": "taker", "directory_id": "d5"},
            # Another org's link to "district"'s id must never be read for this org.
            {"org_id": OTHER, "school_id": "district", "directory_id": "d1"},
        ],
        "school_directory": [
            {"id": "d1", "symbol": "614347", "name": "קול אליהו"},
            {"id": "d2", "symbol": "244228", "name": "אולפנת צביה"},
            {"id": "d3", "symbol": "160432", "name": "ברנקו וייס מקיף בית שמש"},
            {"id": "d5", "symbol": "555555", "name": "שם רשמי תפוס"},
            {"id": "d7", "symbol": "777777", "name": "רשמי של ארגון אחר"},
        ],
    })


def _names(ids, org=ORG):
    return school_directory.official_names(_db(), org, [{"id": i, "name": f"fallback-{i}"} for i in ids])


def test_linked_school_gets_directory_name():
    assert _names(["linked"])["linked"] == "קול אליהו"


def test_unlinked_unique_symbol_gets_directory_name():
    assert _names(["by_symbol"])["by_symbol"] == "אולפנת צביה"


def test_symbol_shared_by_two_org_schools_keeps_org_names():
    names = _names(["dup1", "dup2"])
    assert names == {"dup1": "הרצוג גזר", "dup2": "בית שמש ברנקו"}


def test_entry_linked_to_another_school_is_not_borrowed():
    assert _names(["taken"])["taken"] == "כינוי"


def test_school_not_in_directory_keeps_org_name():
    assert _names(["unknown"])["unknown"] == "לדוגמא"


def test_district_keeps_org_name_and_ignores_other_orgs_links():
    assert _names(["district"])["district"] == "מחוז דרום"


def test_other_orgs_school_is_never_resolved():
    # Not this org's school → only the caller's own fallback comes back.
    assert _names(["foreign"])["foreign"] == "fallback-foreign"


def test_lookup_failure_falls_back_to_given_names():
    class _Broken:
        def table(self, _name):
            raise RuntimeError("down")
    assert school_directory.official_names(_Broken(), ORG, [{"id": "x", "name": "כינוי"}]) == {"x": "כינוי"}


def test_task_templates_use_official_name():
    school = school_directory.with_official_names(_db(), ORG, [{"id": "linked", "name": "614347 - 1/1 - קול אליהו"}])[0]
    assert tasks_router._render_template("קביעת פגישה - {school_name}", school) == "קביעת פגישה - קול אליהו"
    html = tasks_router._rich_body_to_email_html("<p>לבית הספר {school_name}</p>", school)
    assert "קול אליהו" in html and "1/1" not in html


def test_calendar_subject_official_name_symbol_city():
    db = _db()
    db.tables["schools"][0].update({"principal_name": "רותי כהן", "principal_phone": "050-1234567", "extra_contacts": []})
    subject = schools_router._build_meeting_subject(db, "linked", [{"key": "principal"}], None, "gefen")
    assert subject == "גפן - קול אליהו - 614347 - ירושלים - רותי כהן - 050-1234567"


def test_calendar_subject_skips_missing_parts():
    subject = schools_router._build_meeting_subject(_db(), "district", [], None, None)
    assert subject == "מחוז דרום"
