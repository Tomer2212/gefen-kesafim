"""auth._is_device_revoked's cache: an answer is reused for up to _DEVICE_CACHE_TTL, every disconnect
made through the app (single device or the bulk auto-disconnect) applies at once, a fail-open answer
from a failed lookup is never cached, and a lookup racing a disconnect never stores its stale answer.
Fake db only — nothing touches Supabase."""
import pytest

import auth
from routers import sessions_router


class _Res:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.patch = db, table, {}, None

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def is_(self, *_a):
        return self

    def gt(self, *_a):
        return self

    def limit(self, *_a):
        return self

    @property
    def not_(self):
        return self

    def update(self, patch):
        self.patch = patch
        return self

    def execute(self):
        self.db.calls += 1
        if self.db.on_execute:
            self.db.on_execute()
        if self.db.failing:
            raise RuntimeError("transient failure")
        if self.patch is not None:
            if self.table == "user_sessions":
                for r in self.db.sessions:
                    if r["org_id"] == self.filters.get("org_id") and not r["is_primary"]:
                        r.update(self.patch)
            return _Res([])
        if self.table == "organizations":
            return _Res(self.db.orgs)
        rows = [r for r in self.db.sessions if all(r.get(k) == v for k, v in self.filters.items())]
        return _Res(rows)


class FakeDB:
    def __init__(self):
        self.calls, self.failing, self.on_execute = 0, False, None
        self.sessions = [{"device_id": "d1", "user_id": "u1", "org_id": "o1", "is_primary": False, "revoked_at": None}]
        self.orgs = [{"id": "o1", "session_auto_disconnect_hours": 1, "session_auto_disconnect_next_run_at": None}]

    def table(self, name):
        return _Query(self, name)


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(auth, "get_admin_client", lambda: fake)
    monkeypatch.setattr(sessions_router, "get_admin_client", lambda: fake)
    auth.clear_device_cache()
    yield fake
    auth.clear_device_cache()


def _revoke(db):
    db.sessions[0]["revoked_at"] = "2026-11-30T10:00:00+00:00"


def test_second_check_is_served_from_cache(db):
    assert auth._is_device_revoked("d1", "u1") is False
    calls = db.calls
    assert auth._is_device_revoked("d1", "u1") is False
    assert db.calls == calls


def test_single_disconnect_applies_at_once(db):
    assert auth._is_device_revoked("d1", "u1") is False
    _revoke(db)
    auth.invalidate_device_cache("d1", "u1")
    assert auth._is_device_revoked("d1", "u1") is True


def test_clear_applies_at_once(db):
    assert auth._is_device_revoked("d1", "u1") is False
    _revoke(db)
    auth.clear_device_cache()
    assert auth._is_device_revoked("d1", "u1") is True


def test_failed_lookup_allows_and_is_kept_only_for_the_old_5_seconds(db, monkeypatch):
    _revoke(db)
    db.failing = True
    assert auth._is_device_revoked("d1", "u1") is False  # fail-open, as before
    calls = db.calls
    # During an outage the next requests don't each wait out a failing query again...
    assert auth._is_device_revoked("d1", "u1") is False
    assert db.calls == calls
    # ...but the fail-open answer lasts only the old 5 s, never the full minute.
    db.failing = False
    real = auth.time.monotonic
    monkeypatch.setattr(auth.time, "monotonic", lambda: real() + auth._DEVICE_FAILED_LOOKUP_TTL + 1)
    assert auth._is_device_revoked("d1", "u1") is True


def test_lookup_racing_a_disconnect_does_not_store_its_stale_answer(db):
    def disconnect_mid_lookup():
        db.on_execute = None
        auth.invalidate_device_cache("d1", "u1")

    db.on_execute = disconnect_mid_lookup
    auth._is_device_revoked("d1", "u1")
    calls = db.calls
    auth._is_device_revoked("d1", "u1")
    assert db.calls > calls  # nothing was stored — the second check asked the db again


def test_entries_expire(db, monkeypatch):
    auth._is_device_revoked("d1", "u1")
    calls = db.calls
    real = auth.time.monotonic
    monkeypatch.setattr(auth.time, "monotonic", lambda: real() + auth._DEVICE_CACHE_TTL + 1)
    auth._is_device_revoked("d1", "u1")
    assert db.calls > calls


def test_auto_disconnect_applies_at_once(db, monkeypatch):
    class _Req:
        headers = {"X-Cron-Secret": "s3cret"}

    monkeypatch.setattr(sessions_router, "CRON_SECRET", "s3cret")
    assert auth._is_device_revoked("d1", "u1") is False
    result = sessions_router.auto_disconnect(_Req())
    assert result["orgs_processed"] == 1
    assert db.sessions[0]["revoked_at"]
    assert auth._is_device_revoked("d1", "u1") is True
