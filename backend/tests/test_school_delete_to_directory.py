"""Deleting a client school: a school the national directory knows goes back to the directory
(status 'directory' — meetings and details kept, open to everyone); only a school the directory
doesn't know goes to the recycle bin. And the meetings import takes unknown schools from the
directory instead of creating recycle-bin "historical" schools. Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import schools_router  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

ORG = "org-1"
ENTRY = {"id": "dir-1", "symbol": "110023", "name": "בית יעקב", "city": "ירושלים", "missing_since": None}


def _db(schools):
    return FakeDb({"school_directory": [dict(ENTRY)], "school_directory_links": [], "schools": schools,
                   "school_activity": [], "organizations": [{"id": ORG, "directory_enabled": True}]})


def test_deleting_a_school_in_the_directory_returns_it_there():
    db = _db([{"id": "s-1", "org_id": ORG, "symbol": "110023", "status": "active", "client_type": "school",
               "restrict_access_to": ["u-2"]}])
    assert schools_router._soft_delete_school(db, "s-1", ORG, "u-1", None) == "directory"
    school = db.tables["schools"][0]
    assert (school["status"], school["restrict_access_to"]) == ("directory", None)
    assert db.tables["school_directory_links"][0]["school_id"] == "s-1"


def test_deleting_a_school_unknown_to_the_directory_goes_to_the_recycle_bin():
    db = _db([{"id": "s-1", "org_id": ORG, "symbol": "999999", "status": "active", "client_type": "school"}])
    assert schools_router._soft_delete_school(db, "s-1", ORG, "u-1", None) == "pending_deletion"
    assert db.tables["schools"][0]["status"] == "pending_deletion"


def test_import_takes_unknown_schools_from_the_directory(monkeypatch):
    db = _db([])
    monkeypatch.setattr(schools_router, "get_admin_client", lambda: db)
    body = schools_router.MeetingImportHistoricalSchoolsIn(schools=[{"symbol": "110023"}, {"symbol": "4242"}])
    res = schools_router.create_historical_schools_for_import(body, {"id": "u-1", "org_id": ORG, "role": "manager"})
    assert res["not_in_directory"] == ["4242"] and not res["errors"]
    school = next(s for s in db.tables["schools"] if s["id"] == res["created"]["110023"])
    assert school["status"] == "directory"
    assert len(db.tables["schools"]) == 1  # nothing created for the unknown symbol
