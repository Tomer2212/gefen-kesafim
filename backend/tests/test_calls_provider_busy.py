"""A district card with ~65 manually linked calls sent ~70 EXM requests per load; EXM answered
429, the card showed "שגיאה בטעינת השיחות" and meetings logged for past days never got their
calls (2026-12-01). Covers: the 429 retry, manual-link snapshots, and the day-sync retry queue.
Fully offline."""
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import HTTPException  # noqa: E402

from integrations.calls import exm_adapter  # noqa: E402
from routers import calls_router, schools_router as sr  # noqa: E402
from tests import fake_supabase  # noqa: E402

ORG, SCHOOL = "org", "s1"
DAY = (date.today() - timedelta(days=10)).isoformat()
OTHER_DAY = (date.today() - timedelta(days=20)).isoformat()


# --- 429 from EXM -------------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


def _fake_post(monkeypatch, responses):
    sent = []

    def post(url, json=None, headers=None):
        sent.append(url)
        return responses.pop(0)

    monkeypatch.setattr(exm_adapter._client, "post", post)
    monkeypatch.setattr(exm_adapter.time, "sleep", lambda _s: None)
    return sent


def test_rate_limit_is_retried_then_succeeds(monkeypatch):
    sent = _fake_post(monkeypatch, [_Resp(429), _Resp(429), _Resp(200, {"calls": [], "metadata": {}})])
    assert exm_adapter.pull_calls({"api_key": "k"}, f"{DAY}T00:00:00", f"{DAY}T23:59:59") == []
    assert len(sent) == 3


def test_other_bad_answer_fails_at_once_as_before(monkeypatch):
    # e.g. a maintenance page — not "busy", no waiting.
    sent = _fake_post(monkeypatch, [_Resp(503, None)])
    with pytest.raises(HTTPException) as err:
        exm_adapter.pull_calls({"api_key": "k"}, f"{DAY}T00:00:00", f"{DAY}T23:59:59")
    assert err.value.status_code == 502 and len(sent) == 1


def test_dropped_pooled_connection_is_retried_once(monkeypatch):
    import httpx
    responses = [httpx.RemoteProtocolError("Server disconnected"), _Resp(200, {"calls": [], "metadata": {}})]

    def post(url, json=None, headers=None):
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(exm_adapter._client, "post", post)
    assert exm_adapter.pull_calls({"api_key": "k"}, f"{DAY}T00:00:00", f"{DAY}T23:59:59") == []
    assert responses == []


def test_lasting_rate_limit_is_a_clear_429_not_a_502(monkeypatch):
    _fake_post(monkeypatch, [_Resp(429) for _ in range(4)])
    with pytest.raises(exm_adapter.ProviderBusy) as err:
        exm_adapter.pull_calls({"api_key": "k"}, f"{DAY}T00:00:00", f"{DAY}T23:59:59")
    assert err.value.status_code == 429  # not in the frontend's auto-retried 502/503/504


# --- manual-link snapshots ----------------------------------------------------------------------

def _raw(cid, day=DAY):
    return {"call_id": cid, "direction": "outgoing", "counterpart_phone": "0509999999", "agent_key": "972500000000",
            "agent_label": "line", "start_time": f"{day}T08:00:00Z", "duration_seconds": 60, "status": "ANSWER",
            "recording_available": False, "ai_summary_available": False}


class Env:
    def __init__(self, monkeypatch):
        self.db = fake_supabase.FakeDb()
        self.fetched: list = []
        self.provider: dict = {}
        monkeypatch.setattr(calls_router, "get_admin_client", lambda: self.db)
        monkeypatch.setattr(calls_router, "_get_integration_config",
                            lambda _org: {"provider": "exm", "enabled": True, "config": {}})
        monkeypatch.setattr(calls_router, "_exm_pull_split", lambda *a, **k: [])

        def pull_calls(_cfg, date_from, date_to, call_id=None, **_k):
            self.fetched.append(call_id)
            return [self.provider[call_id]] if call_id in self.provider else []

        monkeypatch.setattr(calls_router.exm_adapter, "pull_calls", pull_calls)
        monkeypatch.setattr(calls_router, "_enrich_raw_calls", lambda _org, _p, raw: [
            {**c, "school_id": None, "linked_school_ids": [SCHOOL], "excluded_school_ids": []} for c in raw])
        self.db.table("schools").insert({"id": SCHOOL, "org_id": ORG}).execute()

    def link(self, cid, **extra):
        self.db.table("calls_call_school_links").insert(
            {"org_id": ORG, "call_id": cid, "school_id": SCHOOL, "state": "linked", **extra}).execute()

    def pull(self, day=DAY):
        return calls_router._pull_school_calls(ORG, SCHOOL, f"{day}T00:00:00", f"{day}T23:59:59")


def test_snapshotted_link_never_asks_the_provider(monkeypatch):
    env = Env(monkeypatch)
    env.link("a", call_time=f"{DAY}T08:00:00Z", call_snapshot=_raw("a"))
    assert [c["call_id"] for c in env.pull()] == ["a"]
    assert env.fetched == []


def test_link_without_snapshot_is_fetched_once_and_saved(monkeypatch):
    env = Env(monkeypatch)
    env.link("a")
    env.provider["a"] = _raw("a")
    assert [c["call_id"] for c in env.pull()] == ["a"]
    row = env.db.table("calls_call_school_links").select("*").execute().data[0]
    assert row["call_snapshot"]["call_id"] == "a" and row["call_time"] == f"{DAY}T08:00:00Z"
    env.pull()
    assert env.fetched == ["a"]


def test_link_of_another_day_is_not_fetched(monkeypatch):
    env = Env(monkeypatch)
    env.link("a", call_time=f"{OTHER_DAY}T08:00:00Z")
    assert env.pull() == []
    assert env.fetched == []


def test_unreadable_stored_time_never_hides_the_call(monkeypatch):
    env = Env(monkeypatch)
    env.link("a", call_time="garbage")
    env.provider["a"] = _raw("a")
    assert [c["call_id"] for c in env.pull()] == ["a"]
    assert env.fetched == ["a"]


def test_a_call_that_just_ended_is_not_frozen(monkeypatch):
    # Its recording may still be processing — fetched again next time instead.
    from datetime import datetime, timezone
    env = Env(monkeypatch)
    today = date.today().isoformat()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    env.link("a")
    env.provider["a"] = {**_raw("a", day=today), "start_time": now}
    monkeypatch.setattr(calls_router, "_israel_naive", lambda _t: f"{today}T12:00:00")
    env.pull(day=today)
    row = env.db.table("calls_call_school_links").select("*").execute().data[0]
    assert row.get("call_snapshot") is None and row.get("call_time") is None


def test_client_sent_time_is_never_stored():
    # A manager's link carries an unverified time; only provider data may be stored.
    assert calls_router._link_time_fields(None) == {}
    assert calls_router._link_time_fields(_raw("a"))["call_time"] == f"{DAY}T08:00:00Z"


def test_snapshot_from_an_enriched_call_keeps_the_line():
    enriched = {**_raw("a"), "representative_code": "972511111111", "representative_name": "x"}
    del enriched["agent_key"], enriched["agent_label"]
    snap = calls_router._link_snapshot(enriched)
    assert snap["agent_key"] == "972511111111" and snap["agent_label"] == "x"
    assert set(snap) == set(calls_router._LINK_SNAPSHOT_FIELDS)


# --- failed day sync is retried -----------------------------------------------------------------

def test_failed_day_sync_is_queued_and_cleared_on_success(monkeypatch):
    db = fake_supabase.FakeDb()
    monkeypatch.setattr(sr, "get_admin_client", lambda: db)
    monkeypatch.setattr(calls_router, "_get_integration_config",
                        lambda _org: {"provider": "exm", "enabled": True, "config": {}})
    monkeypatch.setattr(sr, "_maybe_auto_complete_meeting", lambda *a: None)
    busy = {"on": True}

    def pull_school(*_a):
        if busy["on"]:
            raise exm_adapter.ProviderBusy()
        return []

    monkeypatch.setattr(calls_router, "_pull_school_calls", pull_school)
    db.table("meetings").insert({"id": "m1", "school_id": SCHOOL, "meeting_date": DAY, "status": "completed"}).execute()

    sr._sync_school_days_calls(ORG, [(SCHOOL, DAY)])
    rows = db.table("calls_day_sync_retry").select("*").execute().data
    assert len(rows) == 1 and rows[0]["attempts"] == 1

    # Not due yet → nothing retried.
    assert sr.retry_failed_day_syncs(ORG) == 0
    db.table("calls_day_sync_retry").update({"next_try_at": "2000-01-01T00:00:00+00:00"}).execute()
    busy["on"] = False
    assert sr.retry_failed_day_syncs(ORG) == 1
    assert db.table("calls_day_sync_retry").select("*").execute().data == []


def test_day_sync_retry_gives_up_after_the_last_delay(monkeypatch):
    db = fake_supabase.FakeDb()
    monkeypatch.setattr(sr, "get_admin_client", lambda: db)
    for _ in range(len(sr._DAY_SYNC_RETRY_DELAYS_MINUTES)):
        sr._queue_day_sync_retry(ORG, SCHOOL, DAY, HTTPException(status_code=429, detail="busy"))
    assert db.table("calls_day_sync_retry").select("*").execute().data[0]["attempts"] == len(sr._DAY_SYNC_RETRY_DELAYS_MINUTES)
    sr._queue_day_sync_retry(ORG, SCHOOL, DAY, HTTPException(status_code=429, detail="busy"))
    assert db.table("calls_day_sync_retry").select("*").execute().data == []
