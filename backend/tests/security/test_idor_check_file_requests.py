"""Cross-org checks for "בקשת קבצים לבדיקה" (routers/check_file_requests_router.py and
POST /analyze/check-file-requests/{batch_id}/run-check). Same conventions as
test_idor_cross_org_extended.py: org A is only ever read; anything written is an Org B
(sandbox) row this file creates and deletes itself. No email is ever sent: the positive
send/request-again tests stop at a validation error that comes after the org check."""
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ORG_A_SCHOOL_ID, ORG_B_ID, ORG_B_OWNER_ID, ORG_B_SCHOOL_ID

YEAR = "תשפ\"ז"


@pytest.fixture
def org_b_request(admin_db):
    """A sent request of Org B's sandbox school, with no files."""
    row = {
        "id": str(uuid.uuid4()),
        "org_id": ORG_B_ID,
        "school_id": ORG_B_SCHOOL_ID,
        "academic_year": YEAR,
        "batch_id": str(uuid.uuid4()),
        "message_type": "request",
        "token": secrets.token_urlsafe(32),
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
        "recipient_email": "idor-test@example.com",
        "requested_items": {"items": [], "divisions": [], "multi_division": False, "no_baseline_this_year": True},
        "status": "sent",
        "sent_by": ORG_B_OWNER_ID,
        # Last month, so the sandbox school's monthly limit is never touched by this test.
        "sent_at": (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(),
    }
    admin_db.table("check_file_requests").insert(row).execute()
    try:
        yield row
    finally:
        admin_db.table("check_file_requests").delete().eq("id", row["id"]).execute()


def test_options_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/check-file-requests/options", params={"academic_year": YEAR})
    assert resp.status_code in (403, 404)


def test_options_same_org_still_works(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests/options", params={"academic_year": YEAR})
    assert resp.status_code == 200
    assert resp.json()["monthly_limit"] == 5


def test_list_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/check-file-requests")
    assert resp.status_code in (403, 404)


def test_list_same_org_still_works(org_b_client, org_b_request):
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests", params={"batch_id": org_b_request["batch_id"]})
    assert resp.status_code == 200
    assert [b["batch_id"] for b in resp.json()["batches"]] == [org_b_request["batch_id"]]


def test_send_cross_org_rejected(org_a_client):
    resp = org_a_client.post(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests", json={
        "academic_year": YEAR, "recipients": [{"email": "x@example.com"}],
        "body_html": "<p>{files_list}</p><p>{upload_link}</p><p>{expires_date}</p>",
    })
    assert resp.status_code in (403, 404)


def test_send_same_org_passes_org_check(org_b_client):
    # A non-contact address is refused AFTER the org check — proves access without emailing anyone.
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests", json={
        "academic_year": YEAR, "recipients": [{"email": "not-a-contact@example.com"}],
        "body_html": "<p>{files_list}</p><p>{upload_link}</p><p>{expires_date}</p>",
    })
    assert resp.status_code == 400


def test_request_missing_cross_org_rejected(org_a_client, org_b_request):
    resp = org_a_client.post(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests/{org_b_request['id']}/request-missing")
    assert resp.status_code in (403, 404)


def test_request_missing_other_school_path_rejected(org_b_client, org_b_request):
    # The request id must belong to the school in the path.
    resp = org_b_client.post(f"/schools/{ORG_A_SCHOOL_ID}/check-file-requests/{org_b_request['id']}/request-missing")
    assert resp.status_code in (403, 404)


def test_request_missing_same_org_passes_org_check(org_b_client, org_b_request):
    # Nothing was asked, so nothing is missing: 400 after the org check, no email.
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests/{org_b_request['id']}/request-missing")
    assert resp.status_code == 400


def test_download_cross_org_rejected(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests/files/{uuid.uuid4()}/download")
    assert resp.status_code in (403, 404)


def test_download_same_org_unknown_file_404(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/check-file-requests/files/{uuid.uuid4()}/download")
    assert resp.status_code == 404


def test_run_check_cross_org_rejected(org_a_client, org_b_request):
    resp = org_a_client.post(f"/analyze/check-file-requests/{org_b_request['batch_id']}/run-check")
    assert resp.status_code in (403, 404)


def test_run_check_same_org_passes_org_check(org_b_client, org_b_request):
    # No files uploaded yet: 400 after the org check.
    resp = org_b_client.post(f"/analyze/check-file-requests/{org_b_request['batch_id']}/run-check")
    assert resp.status_code == 400
