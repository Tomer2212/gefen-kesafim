"""meeting_call_questions endpoints: another org's question is never readable or answerable;
the same org's owner still works."""

import pytest

from tests.security.conftest import ORG_B_ID, ORG_B_SCHOOL_ID


@pytest.fixture
def org_b_question(admin_db):
    row = admin_db.table("meeting_call_questions").insert({
        "org_id": ORG_B_ID, "school_id": ORG_B_SCHOOL_ID, "meeting_date": "2026-12-01",
        "call_id": "pytest-meeting-call-question", "candidate_meeting_ids": [], "asked_user_ids": [],
        "call_time": "2026-12-01T08:00:00Z", "duration_seconds": 60,
    }).execute().data[0]
    yield row
    admin_db.table("meeting_call_questions").delete().eq("id", row["id"]).execute()


def test_meeting_call_question_cross_org_rejected(org_a_client, org_b_question):
    qid = org_b_question["id"]
    assert org_a_client.get(f"/schools/meetings/call-questions/{qid}").status_code == 404
    resp = org_a_client.post(f"/schools/meetings/call-questions/{qid}/answer", json={"meeting_id": None})
    assert resp.status_code == 404


def test_meeting_call_question_same_org_still_works(org_b_client, org_b_question):
    qid = org_b_question["id"]
    assert org_b_client.get(f"/schools/meetings/call-questions/{qid}").status_code == 200
    resp = org_b_client.post(f"/schools/meetings/call-questions/{qid}/answer", json={"meeting_id": None})
    assert resp.status_code == 200
    assert resp.json()["question"]["status"] == "not_related"


def test_meeting_call_question_attach_to_other_org_meeting_rejected(org_b_client, org_b_question):
    # A meeting id outside the question's school/day is refused, not linked.
    from tests.security.conftest import ORG_A_MEETING_ID
    resp = org_b_client.post(f"/schools/meetings/call-questions/{org_b_question['id']}/answer",
                             json={"meeting_id": ORG_A_MEETING_ID})
    assert resp.status_code == 400


def test_day_wide_no_closes_the_same_days_questions_only(admin_db, org_b_client, make_client):
    from tests.security.conftest import ORG_B_OWNER_ID, ORG_B_MANAGER_ID, _user
    base = {"org_id": ORG_B_ID, "school_id": ORG_B_SCHOOL_ID, "candidate_meeting_ids": [],
            "call_time": "2026-12-02T08:00:00Z", "duration_seconds": 30}
    rows = admin_db.table("meeting_call_questions").insert([
        {**base, "meeting_date": "2026-12-02", "call_id": "pytest-day-1", "asked_user_ids": [ORG_B_OWNER_ID]},
        {**base, "meeting_date": "2026-12-02", "call_id": "pytest-day-2", "asked_user_ids": [ORG_B_OWNER_ID]},
        {**base, "meeting_date": "2026-12-03", "call_id": "pytest-day-3", "asked_user_ids": [ORG_B_OWNER_ID]},
        {**base, "meeting_date": "2026-12-02", "call_id": "pytest-day-4", "asked_user_ids": [ORG_B_MANAGER_ID]},
    ]).execute().data
    ids = {r["call_id"]: r["id"] for r in rows}
    try:
        # Not the person asked: no day-wide answer.
        manager = make_client(_user(ORG_B_MANAGER_ID, ORG_B_ID, "manager"))
        r = manager.post(f"/schools/meetings/call-questions/{ids['pytest-day-2']}/answer",
                         json={"meeting_id": None, "apply_to_day": True})
        assert r.status_code == 200 and r.json()["closed_question_ids"] == []
        admin_db.table("meeting_call_questions").update({"status": "pending", "applies_to_day": False}) \
            .eq("id", ids["pytest-day-2"]).execute()

        r = org_b_client.post(f"/schools/meetings/call-questions/{ids['pytest-day-1']}/answer",
                              json={"meeting_id": None, "apply_to_day": True})
        assert r.status_code == 200
        assert r.json()["closed_question_ids"] == [ids["pytest-day-2"]]
        status = {x["call_id"]: x["status"] for x in admin_db.table("meeting_call_questions")
                  .select("call_id, status").in_("id", list(ids.values())).execute().data}
        assert status == {"pytest-day-1": "not_related", "pytest-day-2": "not_related",
                          "pytest-day-3": "pending", "pytest-day-4": "pending"}
    finally:
        admin_db.table("meeting_call_questions").delete().in_("id", list(ids.values())).execute()
