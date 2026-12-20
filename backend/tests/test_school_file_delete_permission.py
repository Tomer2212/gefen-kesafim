"""Who may delete a file in the school card's "קבצים" area, and that every upload / delete is
written to "תיעוד פעולות" (school_activity).

Owner: any file. Otherwise only with can_delete_school_files — a manager deletes files uploaded by
managers/advisors (never the owner's, nor one whose uploader is unknown), an advisor only their own.

Fully offline: the Supabase client is faked; nothing real is read or written.
"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import schools_router  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

SCHOOL = "school-1"
ORG = "org-1"
OWNER = {"id": "u-owner", "role": "owner", "org_id": ORG, "full_name": "בעלים"}
MANAGER = {"id": "u-mgr", "role": "manager", "org_id": ORG, "full_name": "מנהל"}
MANAGER2 = {"id": "u-mgr2", "role": "manager", "org_id": ORG, "full_name": "מנהל 2"}
ADVISOR = {"id": "u-adv", "role": "advisor", "org_id": ORG, "full_name": "יועץ"}
ADVISOR2 = {"id": "u-adv2", "role": "advisor", "org_id": ORG, "full_name": "יועץ 2"}


@pytest.fixture
def permission(monkeypatch):
    """Sets the effective can_delete_school_files answer for non-owners."""
    state = {"allowed": True}
    monkeypatch.setattr(schools_router, "_check_permission",
                        lambda db, user, perm: state["allowed"] if perm == "can_delete_school_files" else True)
    return state


@pytest.mark.parametrize("user, author_id, author_role, allowed", [
    (OWNER, "u-adv", "advisor", True),
    (OWNER, "u-mgr", "manager", True),
    (OWNER, "u-gone", None, True),
    (MANAGER, "u-mgr", "manager", True),          # own file
    (MANAGER, "u-adv", "advisor", True),          # an advisor's
    (MANAGER, "u-mgr2", "manager", True),         # another manager's
    (MANAGER, "u-owner", "owner", False),         # never the owner's
    (MANAGER, "u-gone", None, False),             # unknown uploader — may have been the owner
    (ADVISOR, "u-adv", "advisor", True),          # own file
    (ADVISOR, "u-adv2", "advisor", False),
    (ADVISOR, "u-mgr", "manager", False),
    (ADVISOR, "u-owner", "owner", False),
])
def test_refusal_rule(permission, user, author_id, author_role, allowed):
    refusal = schools_router._school_file_delete_refusal(None, user, author_id, author_role)
    assert (refusal is None) == allowed


@pytest.mark.parametrize("user, author_id, author_role", [
    (MANAGER, "u-mgr", "manager"),
    (MANAGER, "u-adv", "advisor"),
    (ADVISOR, "u-adv", "advisor"),
])
def test_permission_off_blocks_everyone_but_owner(permission, user, author_id, author_role):
    permission["allowed"] = False
    assert schools_router._school_file_delete_refusal(None, user, author_id, author_role)
    assert schools_router._school_file_delete_refusal(None, OWNER, author_id, author_role) is None


class _Storage:
    def __init__(self):
        self.removed = []

    def from_(self, _bucket):
        return self

    def remove(self, keys):
        self.removed.extend(keys)


def _db_with_file(author):
    db = FakeDb({
        "school_files": [{
            "id": "f-1", "school_id": SCHOOL, "author_id": author["id"], "description": "תכנון",
            "storage_key": "school-files/school-1/abc.xlsx", "file_name": "doch.xlsx",
            "created_at": "2026-12-20T13:09:00+00:00",
        }],
        "profiles": [{"id": u["id"], "role": u["role"], "full_name": u["full_name"]}
                     for u in (OWNER, MANAGER, ADVISOR, ADVISOR2)],
    })
    db.storage = _Storage()
    return db


@pytest.fixture
def wired(monkeypatch, permission):
    def _wire(db):
        monkeypatch.setattr(schools_router, "get_admin_client", lambda: db)
        monkeypatch.setattr(schools_router, "_require_school_in_org", lambda *a, **k: None)
        return db
    return _wire


def test_delete_logs_who_deleted_which_file(wired):
    db = wired(_db_with_file(ADVISOR))
    schools_router.delete_school_file(SCHOOL, "f-1", MANAGER, x_client_surface="school_card")

    assert db.tables["school_files"] == []
    assert db.storage.removed == ["school-files/school-1/abc.xlsx"]
    [log] = db.tables["school_activity"]
    assert log["action"] == "file_deleted"
    assert log["actor_id"] == MANAGER["id"]
    assert log["source"] == "school_card"
    gone = log["changes"]["file"]["from"]
    assert gone["file_name"] == "doch.xlsx"
    assert gone["description"] == "תכנון"
    assert gone["uploaded_by_id"] == ADVISOR["id"]
    assert gone["uploaded_by_name"] == ADVISOR["full_name"]
    assert log["changes"]["file"]["to"] is None


def test_refused_delete_keeps_file_and_logs_nothing(wired):
    db = wired(_db_with_file(OWNER))
    with pytest.raises(HTTPException) as exc:
        schools_router.delete_school_file(SCHOOL, "f-1", MANAGER, x_client_surface="school_card")
    assert exc.value.status_code == 403
    assert "הבעלים" in exc.value.detail
    assert len(db.tables["school_files"]) == 1
    assert db.storage.removed == []
    assert not db.tables.get("school_activity")


def test_advisor_cannot_delete_another_advisors_file(wired):
    db = wired(_db_with_file(ADVISOR2))
    with pytest.raises(HTTPException) as exc:
        schools_router.delete_school_file(SCHOOL, "f-1", ADVISOR)
    assert exc.value.status_code == 403
    assert len(db.tables["school_files"]) == 1


def test_upload_logs_the_file(wired, monkeypatch):
    import asyncio

    db = wired(FakeDb())

    class _UpStorage:
        def from_(self, _b):
            return self

        def upload(self, key, data):
            self.key = key

    db.storage = _UpStorage()

    class _Upload:
        filename = "תקציב.xlsx"

        async def read(self):
            return b"data"

    created = asyncio.run(schools_router.upload_school_file(
        SCHOOL, ADVISOR, file=_Upload(), description=" תיאור ", x_client_surface="school_card"))

    assert created["file_name"] == "תקציב.xlsx"
    [log] = db.tables["school_activity"]
    assert log["action"] == "file_uploaded"
    assert log["actor_id"] == ADVISOR["id"]
    assert log["changes"] == {"file": {"from": None, "to": {"file_name": "תקציב.xlsx", "description": "תיאור"}}}
