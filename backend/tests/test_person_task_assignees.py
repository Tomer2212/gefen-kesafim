"""ניהול → משימות → אנשי הארגון → "ערוך משימה": adding / removing the people a task is on
(PATCH /person-tasks/{id} with user_ids / schools / add_school_ids), and the activation of a
scheduled "משתמשים ספציפיים" task (used to go active with no targets at all)."""
import contextlib
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import person_tasks_router as ptr  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

ORG = "org-1"
OTHER_ORG = "org-2"
CREATOR = {"id": "u-mgr", "org_id": ORG, "role": "manager", "full_name": "מנהלת"}


class _Bucket:
    def __init__(self, removed):
        self.removed = removed

    def remove(self, keys):
        self.removed.extend(keys)


class _Storage:
    def __init__(self):
        self.removed = []

    def from_(self, _bucket):
        return _Bucket(self.removed)


@pytest.fixture
def env(monkeypatch):
    db = FakeDb({
        "profiles": [
            {"id": "u-mgr", "org_id": ORG, "role": "manager", "full_name": "מנהלת"},
            {"id": "u-owner", "org_id": ORG, "role": "owner", "full_name": "בעלים"},
            {"id": "a1", "org_id": ORG, "role": "advisor", "full_name": "דנה"},
            {"id": "a2", "org_id": ORG, "role": "advisor", "full_name": "יוסי"},
            {"id": "a3", "org_id": ORG, "role": "advisor", "full_name": "רותי"},
            {"id": "x1", "org_id": OTHER_ORG, "role": "advisor", "full_name": "זר"},
        ],
        "schools": [
            {"id": "s1", "name": "בית ספר א", "stage": "yesodi"},
            {"id": "s2", "name": "בית ספר ב", "stage": "yesodi"},
            {"id": "s3", "name": "שש שנתי", "stage": "sheshshnati"},
            {"id": "s4", "name": "שני יועצים", "stage": "yesodi"},
        ],
    })
    db.storage = _Storage()
    sent = []
    monkeypatch.setattr(ptr, "get_admin_client", lambda: db)
    monkeypatch.setattr(ptr, "_require_tasks_manage", lambda user: None)
    monkeypatch.setattr(ptr, "booking_locks", lambda keys: contextlib.nullcontext())
    monkeypatch.setattr(ptr, "_account_divisions_by_school", lambda *a, **k: {})
    monkeypatch.setattr(ptr._schools_router, "_create_notifications", lambda _db, notes, pref_key=None: sent.extend(notes))

    # Card advisors of the schools that can be added (schools mode).
    candidates = {"s2": {"gefen": ["a3"]}, "s3": {"gefen": ["a2"]}, "s4": {"gefen": ["a1", "a2"]}}

    def fake_resolve(_db, org_id, criteria, academic_year, advisor_divisions=None, manual_school_ids=None):
        ids = [sid for sid in (manual_school_ids or []) if sid in candidates]
        schools_map = {s["id"]: s for s in db.tables["schools"] if s["id"] in ids}
        return ids, schools_map, {sid: ["gefen"] for sid in ids}, {sid: candidates[sid] for sid in ids}

    monkeypatch.setattr(ptr, "_resolve_school_advisor_candidates", fake_resolve)
    return db, sent


def _users_task(db, user_ids, status="active"):
    db.tables.setdefault("org_person_tasks", []).append({
        "id": "t1", "org_id": ORG, "created_by": "u-mgr", "name": "משימה", "description": "הסבר",
        "due_date": None, "urgency": 1, "status": status, "assignment_mode": "users",
        "target_user_ids": user_ids, "success_metric": {"kind": "file"}, "academic_year": None,
    })
    if status != "scheduled":
        for uid in user_ids:
            db.tables.setdefault("org_person_task_targets", []).append({
                "id": f"tg-{uid}", "task_id": "t1", "school_id": None, "assignee_ids": [uid],
                "completed": False, "metric_value": None, "notes": None,
            })


def _schools_task(db):
    db.tables.setdefault("org_person_tasks", []).append({
        "id": "t1", "org_id": ORG, "created_by": "u-mgr", "name": "משימה", "description": "הסבר",
        "due_date": None, "urgency": 1, "status": "active", "assignment_mode": "schools",
        "target_school_ids": ["s1"], "target_criteria": {"groups": []}, "advisor_divisions": ["gefen"],
        "success_metric": {"kind": "checkbox"}, "academic_year": None,
    })
    db.tables.setdefault("org_person_task_targets", []).append({
        "id": "tg-s1", "task_id": "t1", "school_id": "s1", "assignee_ids": ["a1", "a2"],
        "completed": False, "metric_value": None, "notes": None, "target_division_type": "yesodi",
    })


def _targets(db):
    return [t for t in db.tables.get("org_person_task_targets", []) if t["task_id"] == "t1"]


def _patch(**body):
    return ptr.patch_person_task("t1", ptr.PersonTaskPatchIn(**body), CREATOR)


def _types(sent):
    return {(n["recipient_id"], n["type"]) for n in sent}


# --- users mode ------------------------------------------------------------------------------

def test_add_and_remove_users(env):
    db, sent = env
    _users_task(db, ["a1", "a2"])
    _patch(user_ids=["a1", "a3"])
    assert sorted(t["assignee_ids"][0] for t in _targets(db)) == ["a1", "a3"]
    task = db.tables["org_person_tasks"][0]
    assert task["target_user_ids"] == ["a1", "a3"]
    assert task["cached_total_targets"] == 2
    assert _types(sent) == {("a3", "person_task_assigned"), ("a2", "person_task_removed")}


def test_removing_someone_who_worked_needs_confirmation(env):
    db, sent = env
    _users_task(db, ["a1", "a2"])
    done = next(t for t in _targets(db) if t["assignee_ids"] == ["a2"])
    done.update({"completed": True, "metric_value": {"file_key": "person-tasks/t1/x.pdf", "filename": "x.pdf"}})

    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=["a1"], name="שם חדש")
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "removes_progress"
    item = exc.value.detail["items"][0]
    assert item["names"] == ["יוסי"] and item["completed"] and item["has_file"]
    # Nothing changed — not the people, not the details.
    assert len(_targets(db)) == 2
    assert db.tables["org_person_tasks"][0]["name"] == "משימה"
    assert sent == []

    _patch(user_ids=["a1"], name="שם חדש", confirm_remove_progress=True)
    assert [t["assignee_ids"] for t in _targets(db)] == [["a1"]]
    assert db.storage.removed == ["person-tasks/t1/x.pdf"]
    assert db.tables["org_person_tasks"][0]["name"] == "שם חדש"
    # a1 stays → "updated"; a2 is gone → "removed" only.
    assert _types(sent) == {("a1", "person_task_updated"), ("a2", "person_task_removed")}


def test_work_done_after_the_warning_is_asked_about_again(env):
    db, _sent = env
    _users_task(db, ["a1", "a2", "a3"])
    by_user = {t["assignee_ids"][0]: t for t in _targets(db)}
    by_user["a2"]["completed"] = True
    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=["a1"])
    shown = [i["target_id"] for i in exc.value.detail["items"]]
    assert shown == ["tg-a2"]

    # Meanwhile a3 (also being removed) uploads a file.
    by_user["a3"]["metric_value"] = {"file_key": "person-tasks/t1/y.pdf", "filename": "y.pdf"}
    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=["a1"], confirm_remove_progress=True, confirmed_target_ids=shown)
    assert {i["target_id"] for i in exc.value.detail["items"]} == {"tg-a2", "tg-a3"}
    assert len(_targets(db)) == 3 and db.storage.removed == []

    _patch(user_ids=["a1"], confirm_remove_progress=True, confirmed_target_ids=["tg-a2", "tg-a3"])
    assert [t["assignee_ids"] for t in _targets(db)] == [["a1"]]


def test_removing_someone_who_did_nothing_needs_no_confirmation(env):
    db, _sent = env
    _users_task(db, ["a1", "a2"])
    _patch(user_ids=["a2"])
    assert [t["assignee_ids"] for t in _targets(db)] == [["a2"]]


def test_user_of_another_org_is_refused(env):
    db, _sent = env
    _users_task(db, ["a1"])
    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=["a1", "x1"])
    assert exc.value.status_code == 400
    assert len(_targets(db)) == 1


def test_manager_cannot_add_the_owner(env):
    db, _sent = env
    _users_task(db, ["a1"])
    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=["a1", "u-owner"])
    assert exc.value.status_code == 403


def test_cannot_remove_everyone(env):
    db, _sent = env
    _users_task(db, ["a1"])
    with pytest.raises(HTTPException) as exc:
        _patch(user_ids=[])
    assert exc.value.status_code == 400


def test_adding_someone_reopens_a_finished_task(env):
    db, _sent = env
    _users_task(db, ["a1"])
    _targets(db)[0]["completed"] = True
    ptr.recompute_person_task_cache(db, "t1")
    assert db.tables["org_person_tasks"][0]["status"] == "archived"
    _patch(user_ids=["a1", "a2"])
    assert db.tables["org_person_tasks"][0]["status"] == "active"


def test_only_the_creator_edits(env):
    db, _sent = env
    _users_task(db, ["a1"])
    other = {"id": "u-owner", "org_id": ORG, "role": "owner"}
    with pytest.raises(HTTPException) as exc:
        ptr.patch_person_task("t1", ptr.PersonTaskPatchIn(user_ids=["a1", "a2"]), other)
    assert exc.value.status_code == 403


def test_task_of_another_org_is_404(env):
    db, _sent = env
    _users_task(db, ["a1"])
    stranger = {"id": "u-mgr", "org_id": OTHER_ORG, "role": "manager"}
    with pytest.raises(HTTPException) as exc:
        ptr.patch_person_task("t1", ptr.PersonTaskPatchIn(user_ids=["a1"]), stranger)
    assert exc.value.status_code == 404


def test_details_only_patch_is_unchanged(env):
    """A tab loaded before this feature sends only the details."""
    db, sent = env
    _users_task(db, ["a1", "a2"])
    _patch(name="חדש", urgency=3)
    assert len(_targets(db)) == 2
    assert db.tables["org_person_tasks"][0]["target_user_ids"] == ["a1", "a2"]
    assert _types(sent) == {("a1", "person_task_updated"), ("a2", "person_task_updated")}


# --- scheduled "משתמשים ספציפיים" ---------------------------------------------------------------

def test_scheduled_users_task_edit_changes_only_the_list(env):
    db, sent = env
    _users_task(db, ["a1"], status="scheduled")
    _patch(user_ids=["a2", "a3"])
    assert _targets(db) == []
    assert db.tables["org_person_tasks"][0]["target_user_ids"] == ["a2", "a3"]
    assert sent == []


def test_scheduled_users_task_activates_with_its_users(env):
    db, sent = env
    _users_task(db, ["a1", "x1", "a2"], status="scheduled")
    result = ptr._try_activate_scheduled_person_task(db, db.tables["org_person_tasks"][0])
    assert result == {"activated": True, "has_problems": False}
    # x1 isn't in the org — left out.
    assert sorted(t["assignee_ids"][0] for t in _targets(db)) == ["a1", "a2"]
    task = db.tables["org_person_tasks"][0]
    assert task["status"] == "active" and task["cached_total_targets"] == 2
    assert _types(sent) == {("a1", "person_task_assigned"), ("a2", "person_task_assigned")}


def test_scheduled_task_is_activated_once(env):
    """Two overlapping runs (or a stale copy of the task) never add the targets twice."""
    db, sent = env
    _users_task(db, ["a1", "a2"], status="scheduled")
    stale = dict(db.tables["org_person_tasks"][0])
    assert ptr._try_activate_scheduled_person_task(db, stale)["activated"] is True
    assert ptr._try_activate_scheduled_person_task(db, stale)["activated"] is False
    assert len(_targets(db)) == 2
    assert len(sent) == 2


def test_activation_uses_the_list_as_edited(env):
    """An edit made after the cron read the task still wins — activation re-reads it."""
    db, _sent = env
    _users_task(db, ["a1"], status="scheduled")
    stale = dict(db.tables["org_person_tasks"][0])
    _patch(user_ids=["a2", "a3"])
    ptr._try_activate_scheduled_person_task(db, stale)
    assert sorted(t["assignee_ids"][0] for t in _targets(db)) == ["a2", "a3"]


# --- schools mode ("יועץ מלווה") -------------------------------------------------------------

def test_remove_one_advisor_of_a_shared_school(env):
    db, sent = env
    _schools_task(db)
    _patch(schools={"s1": ["a1"]})
    assert [t["assignee_ids"] for t in _targets(db)] == [["a1"]]
    assert _types(sent) == {("a2", "person_task_removed")}


def test_add_and_remove_schools(env):
    db, sent = env
    _schools_task(db)
    _patch(schools={}, add_school_ids=["s2", "s3"])
    targets = _targets(db)
    assert sorted(t["school_id"] for t in targets) == ["s2", "s3", "s3"]  # six-year = 2 targets
    assert sorted(t["target_division_type"] for t in targets if t["school_id"] == "s3") == ["beinayim", "tikkon"]
    assert db.tables["org_person_tasks"][0]["target_school_ids"] == ["s2", "s3"]
    # a2 left s1 but is on s3 — not "removed".
    assert _types(sent) == {("a3", "person_task_assigned"), ("a1", "person_task_removed")}


def test_added_school_with_two_advisors_needs_a_choice(env):
    db, _sent = env
    _schools_task(db)
    with pytest.raises(HTTPException) as exc:
        _patch(add_school_ids=["s4"])
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "routing_problems"
    assert len(_targets(db)) == 1

    # A pick outside the school's advisors doesn't count as an answer.
    with pytest.raises(HTTPException):
        _patch(add_school_ids=["s4"], resolved_school_assignees={"s4:gefen": ["a3"]})

    _patch(add_school_ids=["s4"], resolved_school_assignees={"s4:gefen": ["a2"]})
    assert [t["assignee_ids"] for t in _targets(db) if t["school_id"] == "s4"] == [["a2"]]


def test_unknown_school_is_refused(env):
    db, _sent = env
    _schools_task(db)
    with pytest.raises(HTTPException) as exc:
        _patch(add_school_ids=["nope"])
    assert exc.value.status_code == 409
    assert exc.value.detail["unknown_school_ids"] == ["nope"]


def test_school_already_on_the_task_is_not_added_twice(env):
    db, _sent = env
    _schools_task(db)
    _patch(add_school_ids=["s1"])
    assert len(_targets(db)) == 1


def test_removing_a_school_with_a_note_needs_confirmation(env):
    db, _sent = env
    _schools_task(db)
    _targets(db)[0]["notes"] = "דיברתי עם המנהלת"
    with pytest.raises(HTTPException) as exc:
        _patch(schools={}, add_school_ids=["s2"])
    assert exc.value.detail["items"][0]["school_name"] == "בית ספר א"
    assert exc.value.detail["items"][0]["has_note"]


def test_field_metric_completion_is_not_lost_work(env):
    db, _sent = env
    _schools_task(db)
    db.tables["org_person_tasks"][0]["success_metric"] = {"kind": "field", "criteria": {"groups": []}}
    _targets(db)[0]["completed"] = True
    _patch(schools={}, add_school_ids=["s2"])  # no 409
    assert [t["school_id"] for t in _targets(db)] == ["s2"]
