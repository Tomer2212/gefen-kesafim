"""directory_missing.py: a card whose symbol the directory doesn't know → one email to support per
symbol, with what the org entered and the infocenter download steps."""
import pytest

import directory_missing
from fake_supabase import FakeDb

ORG = "11111111-1111-1111-1111-111111111111"
ORG2 = "22222222-2222-2222-2222-222222222222"


def _db():
    return FakeDb({
        "school_directory": [{"id": "d1", "symbol": "100008", "name": "חנמ תבור"}],
        "directory_missing_alerts": [],
        "organizations": [{"id": ORG, "name": "גפני שלו"}, {"id": ORG2, "name": "ארגון שני"}],
        "profiles": [{"id": "u1", "full_name": "טל", "email": "t@x"}],
    })


def _school(symbol="815670", sid="s1", **kw):
    return {"id": sid, "symbol": symbol, "name": "שבילים אלאור", "city": "יהוד", "status": "active",
            "client_type": "school", **kw}


@pytest.fixture
def sent(monkeypatch):
    import routers.signup_router as sr
    out = []
    monkeypatch.setattr(sr, "_send_simple_email", lambda to, subject, body, raise_errors=False: out.append((to, subject, body)))
    return out


def test_known_or_bad_symbol_is_not_recorded():
    db = _db()
    assert directory_missing.record(db, org_id=ORG, school=_school("100008"), actor_id="u1", surface=None) is None
    assert directory_missing.record(db, org_id=ORG, school=_school("12"), actor_id="u1", surface=None) is None
    assert db.tables["directory_missing_alerts"] == []


def test_one_alert_per_symbol_second_org_appended():
    db = _db()
    first = directory_missing.record(db, org_id=ORG, school=_school(), actor_id="u1", surface="school_card")
    assert first
    assert directory_missing.record(db, org_id=ORG2, school=_school(sid="s2"), actor_id=None, surface=None) is None
    rows = db.tables["directory_missing_alerts"]
    assert len(rows) == 1 and [r["org_id"] for r in rows[0]["requested_by"]] == [ORG, ORG2]


@pytest.mark.real_directory_missing
def test_after_school_saved_skips_test_org_and_non_schools(monkeypatch):
    started = []
    monkeypatch.setattr(directory_missing, "send_in_background", started.append)
    db = _db()
    skip_org = next(iter(directory_missing.SKIP_ORG_IDS))
    directory_missing.after_school_saved(db, {"org_id": skip_org, "id": "u1"}, _school(), None)
    directory_missing.after_school_saved(db, {"org_id": ORG, "id": "u1"}, _school(client_type="district"), None)
    directory_missing.after_school_saved(db, {"org_id": ORG, "id": "u1"}, _school(status="directory"), None)
    assert started == []
    directory_missing.after_school_saved(db, {"org_id": ORG, "id": "u1"}, _school(), None)
    assert len(started) == 1


@pytest.mark.real_directory_missing
def test_after_school_saved_never_raises(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("db down")
    monkeypatch.setattr(directory_missing, "record", boom)
    directory_missing.after_school_saved(_db(), {"org_id": ORG, "id": "u1"}, _school(), None)


def test_send_email_content(sent):
    db = _db()
    aid = directory_missing.record(db, org_id=ORG, school=_school(), actor_id="u1", surface=None)
    assert directory_missing.send(db, aid) == "sent"
    to, subject, body = sent[0]
    assert to == directory_missing.SUPPORT_EMAIL
    assert subject == "גפן AI — הארגון גפני שלו הוסיף בית ספר שאינו קיים במאגר: שבילים אלאור (815670)"
    assert "יהוד" in body and "טל" in body and directory_missing.INFOCENTER_URL in body and "איתור" in body
    assert db.tables["directory_missing_alerts"][0]["status"] == "sent"
    assert directory_missing.send(db, aid) == "not_claimed"  # never twice


def test_no_email_when_added_to_directory_meanwhile(sent):
    db = _db()
    aid = directory_missing.record(db, org_id=ORG, school=_school(), actor_id="u1", surface=None)
    db.tables["school_directory"].append({"id": "d2", "symbol": "815670", "name": "שבילים"})
    assert directory_missing.send(db, aid) == "sent" and sent == []


def test_failed_send_retries_then_fails(monkeypatch):
    import routers.signup_router as sr

    def fail(*_a, **_k):
        raise OSError("smtp down")
    monkeypatch.setattr(sr, "_send_simple_email", fail)
    db = _db()
    aid = directory_missing.record(db, org_id=ORG, school=_school(), actor_id="u1", surface=None)
    assert directory_missing.send(db, aid) == "pending"
    assert directory_missing.process_due(db) == {aid: "pending"}
    assert directory_missing.process_due(db) == {aid: "failed"}
    assert directory_missing.process_due(db) == {}
