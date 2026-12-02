"""A school with no "חשבונות במערכת גפן": a check's division is only a guess from report codes
(יסודי and חט"ב share them), so the check writes no goals; saving the school's first accounts
fills the goals from its latest check under the real account (2026-12-02, school 618165)."""
from datetime import datetime

import pytest

import goals_logic
from routers import analyze_router, schools_router
from tests.fake_supabase import FakeDb

SCHOOL = "s-1"
ORG = "o-1"
YEAR = 'תשפ"ז'
RUN_AT = "2026-12-02T09:21:42+00:00"


@pytest.fixture(autouse=True)
def _before_every_target_date(monkeypatch):
    monkeypatch.setattr(goals_logic, "il_now", lambda: datetime(2026, 9, 2, 12, 0, tzinfo=goals_logic._IL_TZ))


def _summary(division="beinayim"):
    return {"division": division, "tikhnun_result": {"overview": {"budget": 100, "planned": 95, "pct_tanuz": 0.08}}}


def _db(stage="", goals=None, accounts=None):
    return FakeDb({
        "schools": [{"id": SCHOOL, "stage": stage, "org_id": ORG}],
        "organizations": [{"id": ORG, "goal_auto_update_enabled": True}],
        "gefen_accounts": accounts or [],
        "check_logs": [{"school_id": SCHOOL, "academic_year": YEAR, "run_at": RUN_AT,
                        "gefen_account_id": None, "summary": _summary()}],
        "check_metrics": [{"school_id": SCHOOL, "division_type": "beinayim", "budget_name": "כללי", "academic_year": YEAR}],
        "school_goals": goals or [],
    })


def _goal(division, key, source="auto", met=True):
    return {"id": f"g-{division}-{key}", "school_id": SCHOOL, "division_type": division, "budget_name": "גפן", "goal_key": key,
            "academic_year": YEAR, "met": met, "notes": [{"source": source, "met": met, "text": "x"}]}


def _goals(db, division):
    return {g["goal_key"]: g["met"] for g in db.tables.get("school_goals", []) if g["division_type"] == division}


def test_check_of_a_school_without_accounts_writes_no_goals():
    db = _db()
    analyze_router._maybe_auto_update_goals(
        db, SCHOOL, None, YEAR, {"tikhnun": _summary()["tikhnun_result"], "summary": _summary()}, "u-1", RUN_AT,
    )
    assert db.tables.get("school_goals", []) == []
    assert db.tables.get("notifications", []) == []


def test_check_of_a_school_with_an_account_still_writes_goals():
    db = _db(stage="beinayim", accounts=[{"id": "a-1", "school_id": SCHOOL, "division_type": "beinayim", "covers": ["chativa"]}])
    analyze_router._maybe_auto_update_goals(
        db, SCHOOL, "a-1", YEAR, {"tikhnun": _summary()["tikhnun_result"], "summary": _summary()}, "u-1", RUN_AT,
    )
    assert _goals(db, "beinayim")["planning_90_jan"] is True
    assert len(db.tables["notifications"]) == 1


def test_defining_yesodi_moves_guessed_goals_and_metrics_to_yesodi():
    db = _db(goals=[_goal("beinayim", "planning_90_jan")])
    schools_router._replace_gefen_accounts(db, SCHOOL, YEAR, [{"covers": ["yesodi"]}])

    assert _goals(db, "beinayim") == {}
    yesodi = _goals(db, "yesodi")
    assert yesodi["planning_90_jan"] is True          # 95% planned >= 90
    assert yesodi["reporting_valid_10_dec"] is False  # 8% reported < 10
    note = next(g for g in db.tables["school_goals"] if g["goal_key"] == "planning_90_jan")["notes"][-1]
    assert note["source"] == "auto" and "02/12/26" in note["text"]
    assert {m["division_type"] for m in db.tables["check_metrics"]} == {"yesodi"}
    assert db.tables.get("notifications", []) == []    # no popup: nobody ran a check


def test_defining_the_guessed_division_keeps_it():
    db = _db(goals=[_goal("beinayim", "planning_90_jan")])
    schools_router._replace_gefen_accounts(db, SCHOOL, YEAR, [{"covers": ["chativa"]}])
    assert _goals(db, "beinayim")["planning_90_jan"] is True
    assert _goals(db, "beinayim")["reporting_valid_10_dec"] is False


def test_a_goal_set_by_hand_is_never_deleted():
    db = _db(goals=[_goal("beinayim", "planning_90_jan", source="manual", met=False)])
    schools_router._replace_gefen_accounts(db, SCHOOL, YEAR, [{"covers": ["yesodi"]}])
    assert _goals(db, "beinayim") == {"planning_90_jan": False}


def test_school_that_already_had_accounts_is_not_rebuilt(monkeypatch):
    calls = []
    monkeypatch.setattr(schools_router, "_rebuild_goals_after_accounts_defined", lambda *a: calls.append(a))
    db = _db(stage="beinayim", accounts=[{"id": "a-1", "school_id": SCHOOL, "division_type": "beinayim", "covers": ["chativa"]}])
    schools_router._replace_gefen_accounts(db, SCHOOL, YEAR, [{"covers": ["chativa"]}, {"covers": ["elyona"]}])
    assert calls == []
