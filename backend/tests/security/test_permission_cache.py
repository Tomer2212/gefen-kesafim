"""_check_permission's short-lived cache: an answer is reused only for the same user + role + org,
an answer reached through a failed lookup is never cached, and a permission changed through the
app applies at once (GET /users/me reflects it immediately).

The unit tests use a fake db. The endpoint tests act on org B (sandbox) only and restore every
permission row they touch."""
import pytest

from routers import schools_router
from routers.schools_router import _check_permission, invalidate_permission_cache
from conftest import ORG_B_ID, ORG_B_MANAGER_ID, ORG_B_OWNER_USER, _user


# ---------------------------------------------------------------------------
# Fake db — just enough of the postgrest chain for _check_permission / _get_owner_id
# ---------------------------------------------------------------------------

class _Res:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, {}

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def execute(self):
        self.db.calls += 1
        if self.db.on_execute:
            self.db.on_execute()
        if self.table in self.db.failing:
            raise RuntimeError("transient failure")
        rows = [r for r in self.db.rows.get(self.table, [])
                if all(r.get(k) == v for k, v in self.filters.items())]
        return _Res(rows)


class FakeDB:
    def __init__(self, rows):
        self.rows, self.calls, self.failing, self.on_execute = rows, 0, set(), None

    def table(self, name):
        return _Query(self, name)


ORG_X, ORG_Y = "org-x", "org-y"
OWNER_X, OWNER_Y = "owner-x", "owner-y"
PERM = "can_add_school"  # system default: manager True, advisor False


def _fake_db():
    return FakeDB({
        "profiles": [{"id": OWNER_X, "role": "owner", "org_id": ORG_X},
                     {"id": OWNER_Y, "role": "owner", "org_id": ORG_Y}],
        "permission_settings": [
            {"owner_id": OWNER_X, "role": "advisor", "permission": PERM, "allowed": True},
            {"owner_id": OWNER_Y, "role": "advisor", "permission": PERM, "allowed": False},
        ],
        "user_permission_overrides": [],
    })


def test_second_check_is_served_from_cache():
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    assert _check_permission(db, user, PERM) is True
    calls = db.calls
    assert _check_permission(db, user, PERM) is True
    assert db.calls == calls


def test_owner_never_queries():
    db = _fake_db()
    assert _check_permission(db, {"id": OWNER_X, "role": "owner", "org_id": ORG_X}, PERM) is True
    assert db.calls == 0


def test_role_is_part_of_the_key():
    db = _fake_db()
    as_advisor = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    as_manager = {"id": "u1", "role": "manager", "org_id": ORG_X}
    db.rows["permission_settings"].append({"owner_id": OWNER_X, "role": "manager", "permission": PERM, "allowed": False})
    assert _check_permission(db, as_advisor, PERM) is True
    assert _check_permission(db, as_manager, PERM) is False


def test_orgs_never_share_an_answer():
    db = _fake_db()
    # Same user id and role in two orgs (never real, but the key must still keep them apart).
    assert _check_permission(db, {"id": "u1", "role": "advisor", "org_id": ORG_X}, PERM) is True
    assert _check_permission(db, {"id": "u1", "role": "advisor", "org_id": ORG_Y}, PERM) is False


def test_answer_from_a_failed_lookup_is_not_cached():
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    db.failing = {"permission_settings"}
    # Falls back to the system default (advisor: False), exactly as before the cache.
    assert _check_permission(db, user, PERM) is False
    db.failing = set()
    assert _check_permission(db, user, PERM) is True


def test_failed_override_lookup_is_not_cached_either():
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    db.rows["user_permission_overrides"].append({"user_id": "u1", "permission": PERM, "allowed": False})
    db.failing = {"user_permission_overrides"}
    assert _check_permission(db, user, PERM) is True  # the override couldn't be read — role default
    db.failing = set()
    assert _check_permission(db, user, PERM) is False


def test_invalidate_applies_a_change_at_once():
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    assert _check_permission(db, user, PERM) is True
    db.rows["user_permission_overrides"].append({"user_id": "u1", "permission": PERM, "allowed": False})
    invalidate_permission_cache()
    assert _check_permission(db, user, PERM) is False


def test_lookup_racing_a_change_does_not_store_its_stale_answer():
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}

    def change_mid_lookup():
        db.on_execute = None
        invalidate_permission_cache()

    db.on_execute = change_mid_lookup
    _check_permission(db, user, PERM)
    calls = db.calls
    _check_permission(db, user, PERM)
    assert db.calls > calls  # nothing was stored — the second check asked the db again


def test_entries_expire(monkeypatch):
    db = _fake_db()
    user = {"id": "u1", "role": "advisor", "org_id": ORG_X}
    _check_permission(db, user, PERM)
    calls = db.calls
    real = schools_router.time.monotonic
    monkeypatch.setattr(schools_router.time, "monotonic", lambda: real() + schools_router._PERMISSION_CACHE_TTL + 1)
    _check_permission(db, user, PERM)
    assert db.calls > calls


# ---------------------------------------------------------------------------
# Through the app, on org B: a change applies immediately
# ---------------------------------------------------------------------------

LIVE_PERM = "can_delete_own_meetings"
ORG_B_AS_ADVISOR = _user(ORG_B_MANAGER_ID, ORG_B_ID, "advisor")


@pytest.fixture
def restore_permission_rows(admin_db):
    """Snapshots org B's rows for LIVE_PERM (advisor default + the test user's override) and
    puts them back exactly afterwards."""
    owner_id = ORG_B_OWNER_USER["id"]
    default_q = lambda: admin_db.table("permission_settings").select("*").eq("owner_id", owner_id).eq("role", "advisor").eq("permission", LIVE_PERM)
    override_q = lambda: admin_db.table("user_permission_overrides").select("*").eq("user_id", ORG_B_MANAGER_ID).eq("permission", LIVE_PERM)
    saved_default, saved_override = default_q().execute().data, override_q().execute().data
    admin_db.table("user_permission_overrides").delete().eq("user_id", ORG_B_MANAGER_ID).eq("permission", LIVE_PERM).execute()
    invalidate_permission_cache()
    try:
        yield
    finally:
        admin_db.table("permission_settings").delete().eq("owner_id", owner_id).eq("role", "advisor").eq("permission", LIVE_PERM).execute()
        admin_db.table("user_permission_overrides").delete().eq("user_id", ORG_B_MANAGER_ID).eq("permission", LIVE_PERM).execute()
        if saved_default:
            admin_db.table("permission_settings").insert(saved_default).execute()
        if saved_override:
            admin_db.table("user_permission_overrides").insert(saved_override).execute()
        invalidate_permission_cache()


def _me_allowed(client) -> bool:
    res = client.get("/schools/users/me")
    assert res.status_code == 200, res.text
    return res.json()[LIVE_PERM]


def test_role_default_change_applies_at_once(make_client, restore_permission_rows):
    advisor, owner = make_client(ORG_B_AS_ADVISOR), make_client(ORG_B_OWNER_USER)
    before = _me_allowed(advisor)
    assert _me_allowed(advisor) == before  # now cached
    res = owner.put("/schools/permissions/defaults", json={"role": "advisor", "permission": LIVE_PERM, "allowed": not before})
    assert res.status_code == 200, res.text
    assert _me_allowed(advisor) == (not before)


def test_user_override_set_and_removed_apply_at_once(make_client, restore_permission_rows):
    advisor, owner = make_client(ORG_B_AS_ADVISOR), make_client(ORG_B_OWNER_USER)
    before = _me_allowed(advisor)
    url = f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}"
    assert owner.put(url, json={"permission": LIVE_PERM, "allowed": not before}).status_code == 200
    assert _me_allowed(advisor) == (not before)
    assert owner.put(url, json={"permission": LIVE_PERM, "allowed": None}).status_code == 200
    assert _me_allowed(advisor) == before
