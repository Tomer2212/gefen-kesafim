"""The daily "היצע מול ביקוש" check of active rounds (round_capacity_daily.py). Fully offline."""
import sys
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_capacity_daily as rcd  # noqa: E402
from tests.fake_supabase import FakeDb, _Query  # noqa: E402

IL = rcd.IL_TZ


def result(*rows):
    """advisors a1 with the given (month, kind, demand, supply, status) rows."""
    return {"months": [], "advisors": [{"id": "a1", "name": "יוסי", "rows": [
        {"month": m, "kind": k, "demand_min": d, "other_demand_min": 0, "supply_min": s, "status": st} for m, k, d, s, st in rows]}]}


def test_due_only_sun_to_thu_at_seven():
    assert rcd.due_now(datetime(2026, 12, 6, 7, 10, tzinfo=IL))      # Sunday
    assert not rcd.due_now(datetime(2026, 12, 6, 8, 0, tzinfo=IL))
    assert not rcd.due_now(datetime(2026, 12, 4, 7, 10, tzinfo=IL))  # Friday


def test_remote_and_self_are_one_line():
    out = rcd.lines(result(("12", "remote", 120, 100, "short"), ("12", "self", 60, 100, "short"), ("12", "physical", 60, 360, "ok")))
    assert set(out) == {"a1|12|remote", "a1|12|physical"} and out["a1|12|remote"]["demand"] == 180


def test_alert_only_when_it_gets_worse_and_unknown_changes_nothing():
    now = rcd.lines(result(("12", "remote", 200, 100, "short")))
    state, alerts = rcd.next_alert_state({}, now)
    assert state == {"a1|12|remote": "short"} and len(alerts) == 1
    # Next day, still short: no second alert.
    assert rcd.next_alert_state(state, now)[1] == []
    # risk → short alerts again; short → risk doesn't.
    assert len(rcd.next_alert_state({"a1|12|remote": "risk"}, now)[1]) == 1
    risk = rcd.lines(result(("12", "remote", 95, 100, "risk")))
    assert rcd.next_alert_state({"a1|12|remote": "short"}, risk) == ({"a1|12|remote": "risk"}, [])
    # A calendar that couldn't be read keeps what was there.
    unknown = rcd.lines(result(("12", "remote", 95, None, "unknown")))
    assert rcd.next_alert_state({"a1|12|remote": "short"}, unknown) == ({"a1|12|remote": "short"}, [])


def test_check_round_stores_and_alerts_the_creator(monkeypatch):
    from routers import rounds_router
    from routers import schools_router
    db = FakeDb({"meeting_rounds": [{"id": "R", "org_id": "o", "name": "סבב דצמבר", "created_by": "m1", "capacity_alerted": None}],
                 "profiles": [{"id": "m1", "org_id": "o", "role": "manager"}, {"id": "o1", "org_id": "o", "role": "owner"}]})
    monkeypatch.setattr(rounds_router, "round_capacity_body", lambda rnd: None)
    monkeypatch.setattr(rounds_router, "capacity_for", lambda body, user, with_details=False: result(("12", "remote", 300, 120, "short")))
    sent = []
    monkeypatch.setattr(schools_router, "_create_notifications", lambda _db, rows, pref_key=None: sent.extend(rows))
    rnd = db.tables["meeting_rounds"][0]
    out = rcd.check_round(db, dict(rnd), datetime(2026, 12, 6, 7, 5, tzinfo=IL))
    assert out["alerts"] == 1 and db.tables["meeting_rounds"][0]["capacity_alerted"] == {"a1|12|remote": "short"}
    assert [n["recipient_id"] for n in sent] == ["m1"] and "חסרות 3 שעות" in sent[0]["data"]["text"]
    # The same tomorrow: stored again, nobody alerted.
    sent.clear()
    rcd.check_round(db, dict(db.tables["meeting_rounds"][0]), datetime(2026, 12, 7, 7, 5, tzinfo=IL))
    assert sent == []


def test_run_checks_due_plan_rounds_a_few_a_tick(monkeypatch):
    monkeypatch.setattr(_Query, "or_", lambda self, _f: self, raising=False)  # the claim (FakeDb has no or_)
    db = FakeDb({"meeting_rounds": [
        {"id": f"R{i}", "org_id": "o", "status": "active", "plan_mode": "plan", "end_date": "2026-12-31", "capacity_checked_at": None}
        for i in range(5)] + [
        {"id": "F", "org_id": "o", "status": "active", "plan_mode": None, "end_date": "2026-12-31"},          # fixed count
        {"id": "E", "org_id": "o", "status": "active", "plan_mode": "plan", "end_date": "2026-11-30"},       # ended
        {"id": "T", "org_id": "o", "status": "active", "plan_mode": "plan", "end_date": "2026-12-31",
         "capacity_checked_at": "2026-12-06T05:01:00+00:00"},                                              # checked today
    ]})
    checked = []
    monkeypatch.setattr(rcd, "check_round", lambda _db, rnd, now: checked.append(rnd["id"]))
    out = rcd.run(db, datetime(2026, 12, 6, 7, 20, tzinfo=IL))
    assert out == {"checked": 3, "due": 5} and checked == ["R0", "R1", "R2"]
    assert rcd.run(db, datetime(2026, 12, 6, 9, 0, tzinfo=IL)) == {"checked": 0}
