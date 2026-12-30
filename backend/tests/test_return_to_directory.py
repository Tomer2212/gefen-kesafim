"""school_directory.return_to_directory: a school that leaves the client list keeps its data,
loses its access restriction, and its live booking links are closed (decided 2026-12-30)."""
import school_directory
from routers.tasks_router import NOT_NEEDED_LINK_CLOSED_MESSAGE


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.filters = db, table, None, []

    def select(self, *a, **k):
        self.op = "select"
        return self

    def update(self, payload):
        self.op = ("update", payload)
        return self

    def __getattr__(self, name):  # eq / is_ / gt / ...: record the filter
        def f(*args):
            self.filters.append((name, *args))
            return self
        return f

    def execute(self):
        self.db.calls.append((self.table, self.op, self.filters))
        return type("R", (), {"data": [{"status": "active", "restrict_access_to": ["u1"]}]})()


class _FakeDb:
    def __init__(self):
        self.calls = []

    def table(self, name):
        return _Query(self, name)


def test_return_to_directory_closes_live_booking_links(monkeypatch):
    monkeypatch.setattr(school_directory.school_activity, "log_school_activity", lambda *a, **k: None)
    db = _FakeDb()
    school_directory.return_to_directory(db, "s1", "o1", "u0", "directory")

    school_update = next(c for c in db.calls if c[0] == "schools" and c[1] != "select")
    assert school_update[1] == ("update", {"status": "directory", "deleted_at": None, "restrict_access_to": None})

    closing = [c for c in db.calls if c[0] == "meeting_booking_tokens"]
    assert len(closing) == 1
    _, op, filters = closing[0]
    assert op == ("update", {"closed_message": NOT_NEEDED_LINK_CLOSED_MESSAGE})
    assert ("eq", "school_id", "s1") in filters and ("eq", "org_id", "o1") in filters
    assert ("is_", "closed_message", "null") in filters  # never overwrites another closing message
    assert any(f[0] == "gt" and f[1] == "expires_at" for f in filters)  # expired links untouched
