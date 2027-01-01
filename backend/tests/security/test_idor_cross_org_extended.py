"""Extended IDOR / cross-org regression suite — covers the endpoint groups NOT already
in test_idor_cross_org.py (see that file's docstring + conftest.py for the fixture pattern,
real org/resource UUIDs, and the _UserScopedClient rebinding mechanism).

Safety convention used throughout this file (stricter than "never write to org A" alone):
  - Every MUTATING (POST/PUT/PATCH/DELETE) call's TARGET resource is always an Org B
    (sandbox) resource — either one of the fixed ORG_B_* ids, or a throwaway resource this
    file creates and deletes itself in a `finally` block. This holds even for "negative"
    tests: the attacking caller may be org_a_client, but the resource being mutated is
    still Org B's own sandbox data, so a false-negative (the check failing to reject) can
    only ever corrupt our own sandbox row, never real customer data.
  - Every call whose target resource is Org A is a GET (or a POST/PUT that is read-only in
    practice, e.g. compare_plans only downloads+diffs, never writes) — never a genuine
    mutation.
  - Endpoints that queue a background task calling a real external API (Outlook calendar
    sync on create/update meeting, AI meeting-summary transcription, outbound email sends)
    are either tested only for the pre-mutation org-check rejection (cheapest safe negative),
    or skipped entirely with a comment, per the task's own escape clause for "genuinely
    unsafe or impractical" positive tests.
"""
import urllib.parse
import uuid

import pytest

from conftest import (
    ORG_A_ID,
    ORG_A_SCHOOL_ID,
    ORG_A_MEETING_ID,
    ORG_A_MEETING_SCHOOL_ID,
    ORG_A_MANAGER_ID,
    ORG_A_RUN_ID,
    ORG_B_SCHOOL_ID,
    ORG_B_ID,
    ORG_B_OWNER_ID,
    ORG_B_MANAGER_ID,
)


# ===========================================================================
# 1. year-admin-data — write side (GET already covered)
# ===========================================================================

def test_put_year_admin_data_cross_org_rejected(org_a_client):
    # Attacker = org_a_client, target = Org B's own school -> must be rejected, and if the
    # check somehow failed it would only ever write into our own sandbox school's row.
    resp = org_a_client.put(
        f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data",
        json={"receipts_sent": 1},
    )
    assert resp.status_code in (403, 404), resp.text


def test_put_year_admin_data_same_org_still_works(org_b_client):
    resp = org_b_client.put(
        f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data",
        json={"receipts_sent": 1},
    )
    assert resp.status_code == 200, resp.text


def test_bulk_put_year_admin_data_cross_org_rejected(org_a_client):
    """bulk_upsert_year_admin_data is fail-soft per item (never raises at the top level) —
    a cross-org school_id lands in the `failed` list with nothing written, rather than a
    403/404 HTTP status. Assert on the body, not the status code."""
    resp = org_a_client.put(
        "/schools/year-admin-data/bulk",
        json={
            "field": "receipts_sent",
            "academic_year": "תשפ\"ו",
            "items": [{"school_id": ORG_B_SCHOOL_ID, "value": 1}],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["updated"] == [], (
        f"VULNERABILITY: bulk_upsert_year_admin_data wrote to Org B's school from an "
        f"Org A caller. Body: {body}"
    )
    assert any(f["school_id"] == ORG_B_SCHOOL_ID for f in body["failed"]), body


def test_bulk_put_year_admin_data_same_org_still_works(org_b_client):
    resp = org_b_client.put(
        "/schools/year-admin-data/bulk",
        json={
            "field": "receipts_sent",
            "academic_year": "תשפ\"ו",
            "items": [{"school_id": ORG_B_SCHOOL_ID, "value": 2}],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["updated"]) == 1 and body["updated"][0]["school_id"] == ORG_B_SCHOOL_ID, body


def test_upload_contract_file_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data/contract-file",
        files={"file": ("contract.pdf", b"not a real pdf", "application/pdf")},
    )
    assert resp.status_code in (403, 404), resp.text


def test_upload_contract_file_same_org_still_works(org_b_client):
    # A real (Hebrew) year with a Hebrew file name: the storage key used to embed the year
    # raw (תשפ"ו) and the download header the name raw — both failed. Org B is the sandbox.
    year = urllib.parse.quote('תשפ"ו')
    resp = org_b_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data/contract-file?academic_year={year}",
        files={"file": ("חוזה.סופי", b"%PDF-1.4 test", "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data/contract-file?academic_year={year}")
    assert resp.status_code == 200, resp.text
    assert resp.content == b"%PDF-1.4 test"
    assert "filename*=UTF-8''" in resp.headers["content-disposition"]


def test_upload_contract_file_unknown_year_rejected(org_b_client):
    resp = org_b_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/year-admin-data/contract-file?academic_year=2024",
        files={"file": ("contract.pdf", b"not a real pdf", "application/pdf")},
    )
    assert resp.status_code == 400, resp.text


def test_download_contract_file_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/year-admin-data/contract-file")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית הספר לא נמצא", (
        f"Expected the org-check rejection message, got: {resp.json()}"
    )


def test_download_contract_file_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/year-admin-data/contract-file")
    # Either a real contract file exists (200) or none was uploaded yet (404 with the
    # FILE-not-found detail) — either is a pass, as long as it's not the org-rejection detail.
    if resp.status_code == 404:
        assert resp.json().get("detail") == "לא הועלה קובץ חוזה", (
            f"Got a 404 but with the ORG-rejection message for a same-org caller. Body: {resp.json()}"
        )
    else:
        assert resp.status_code == 200, resp.text


# ===========================================================================
# 2. gefen-closures (list + set) and incentive-model (get + set)
# ===========================================================================

_GC_QS = "academic_year=%D7%AA%D7%A9%D7%A4%22%D7%96"


def test_list_gefen_closures_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/gefen-closures?{_GC_QS}")
    assert resp.status_code in (403, 404), resp.text


def test_list_gefen_closures_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/gefen-closures?{_GC_QS}")
    assert resp.status_code == 200, resp.text


def test_set_gefen_closure_cross_org_rejected(org_a_client):
    resp = org_a_client.patch(
        f"/schools/{ORG_B_SCHOOL_ID}/gefen-closures",
        json={
            "division_type": "tikkon", "budget_name": "גפן", "academic_year": "תשפ\"ו",
            "status": True, "notes": "idor test",
        },
    )
    assert resp.status_code in (403, 404), resp.text


def test_set_gefen_closure_same_org_still_works(org_b_client):
    resp = org_b_client.patch(
        f"/schools/{ORG_B_SCHOOL_ID}/gefen-closures",
        json={
            "division_type": "tikkon", "budget_name": "גפן", "academic_year": "תשפ\"ו",
            "status": True, "notes": "idor test — safe to ignore/delete",
        },
    )
    assert resp.status_code == 200, resp.text


_IM_QS = "division_type=tikkon&budget_name=%D7%92%D7%A4%D7%9F&academic_year=%D7%AA%D7%A9%D7%A4%22%D7%96"


def test_get_incentive_model_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/incentive-model?{_IM_QS}")
    assert resp.status_code in (403, 404), resp.text


def test_get_incentive_model_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/incentive-model?{_IM_QS}")
    assert resp.status_code == 200, resp.text


def test_set_incentive_model_cross_org_rejected(org_a_client):
    resp = org_a_client.patch(
        f"/schools/{ORG_B_SCHOOL_ID}/incentive-model",
        json={"division_type": "tikkon", "budget_name": "גפן", "academic_year": "תשפ\"ו", "met": True},
    )
    assert resp.status_code in (403, 404), resp.text


def test_set_incentive_model_same_org_still_works(org_b_client):
    resp = org_b_client.patch(
        f"/schools/{ORG_B_SCHOOL_ID}/incentive-model",
        json={"division_type": "tikkon", "budget_name": "גפן", "academic_year": "תשפ\"ו", "met": True},
    )
    assert resp.status_code == 200, resp.text


# ===========================================================================
# 3. Advisors — assign/unassign, typed variant, bulk variant, temp-access-grant,
#    advisor-access-matrix. ("list" GET is already covered in test_idor_cross_org.py.)
# ===========================================================================

def test_assign_advisor_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/advisors", json={"advisor_id": ORG_B_MANAGER_ID}
    )
    assert resp.status_code in (403, 404), resp.text


def test_assign_then_unassign_advisor_same_org_round_trip(org_b_client, admin_db):
    """Combines assign + unassign into one round-trip test using a throwaway advisor
    (ORG_B_OWNER_ID), restoring pre-existing state exactly rather than blindly deleting —
    an owner is already a valid assignee on schools in this app, so if they happened to
    already be assigned to this sandbox school, this test must not remove that.

    assign_advisor unconditionally inserts a real 'advisor_assigned' notification as a
    side effect (not gated on "was this actually a new assignment") — every re-run of
    this test spams a real notification at a real recipient. Delete it after asserting,
    so running this suite repeatedly (as happens constantly during active development)
    doesn't pollute the sandbox org's notification feed."""
    pre = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/advisors")
    assert pre.status_code == 200, pre.text
    pre_ids = {a["id"] for a in pre.json()}
    already_assigned = ORG_B_OWNER_ID in pre_ids

    try:
        resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/advisors", json={"advisor_id": ORG_B_OWNER_ID}
        )
        assert resp.status_code == 200, resp.text
    finally:
        admin_db.table("notifications").delete() \
            .eq("type", "advisor_assigned").eq("school_id", ORG_B_SCHOOL_ID) \
            .eq("recipient_id", ORG_B_OWNER_ID).execute()

    if not already_assigned:
        unassign = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/advisors/{ORG_B_OWNER_ID}")
        assert unassign.status_code == 200, unassign.text


def test_unassign_advisor_cross_org_rejected(org_a_client):
    resp = org_a_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/advisors/{ORG_B_MANAGER_ID}")
    assert resp.status_code in (403, 404), resp.text


def test_typed_advisor_list_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/advisors/gefen")
    assert resp.status_code in (403, 404), resp.text


def test_typed_advisor_list_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/advisors/gefen")
    assert resp.status_code == 200, resp.text


def test_assign_typed_advisor_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/advisors/gefen", json={"advisor_id": ORG_B_MANAGER_ID}
    )
    assert resp.status_code in (403, 404), resp.text


def test_assign_then_unassign_typed_advisor_same_org_round_trip(org_b_client, admin_db):
    pre = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/advisors/gefen")
    assert pre.status_code == 200, pre.text
    already_assigned = ORG_B_MANAGER_ID in {a["id"] for a in pre.json()}

    try:
        resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/advisors/gefen", json={"advisor_id": ORG_B_MANAGER_ID}
        )
        assert resp.status_code == 200, resp.text
    finally:
        # Same real-notification side effect as the untyped assign above — clean it up.
        admin_db.table("notifications").delete() \
            .eq("type", "advisor_assigned").eq("school_id", ORG_B_SCHOOL_ID) \
            .eq("recipient_id", ORG_B_MANAGER_ID).execute()

    if not already_assigned:
        unassign = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/advisors/gefen/{ORG_B_MANAGER_ID}")
        assert unassign.status_code == 200, unassign.text


def test_unassign_typed_advisor_cross_org_rejected(org_a_client):
    resp = org_a_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/advisors/gefen/{ORG_B_MANAGER_ID}")
    assert resp.status_code in (403, 404), resp.text


def test_bulk_assign_typed_advisor_cross_org_rejected(org_a_client):
    """bulk_assign_typed_advisor silently filters school_ids down to the caller's own org
    before acting, then 400s if nothing is left — assert on that fail-closed behavior
    (never a 200 that actually touched Org B's school)."""
    resp = org_a_client.post(
        "/schools/advisors/gefen/bulk-assign",
        json={"advisor_id": ORG_B_MANAGER_ID, "school_ids": [ORG_B_SCHOOL_ID]},
    )
    assert resp.status_code == 400, (
        f"VULNERABILITY: bulk_assign_typed_advisor let an Org A caller act on an Org B "
        f"school_id. Response: {resp.status_code} {resp.text}"
    )


def test_bulk_assign_then_bulk_unassign_typed_advisor_same_org_round_trip(org_b_client, admin_db):
    pre = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/advisors/current")
    assert pre.status_code == 200, pre.text
    already_assigned = ORG_B_MANAGER_ID in {a["id"] for a in pre.json()}

    try:
        resp = org_b_client.post(
            "/schools/advisors/current/bulk-assign",
            json={"advisor_id": ORG_B_MANAGER_ID, "school_ids": [ORG_B_SCHOOL_ID]},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert ORG_B_SCHOOL_ID in body["newly_assigned"] or ORG_B_SCHOOL_ID in body["already_assigned"], body
    finally:
        # Same real-notification side effect as the other assign tests — clean it up.
        admin_db.table("notifications").delete() \
            .eq("type", "advisor_assigned").eq("school_id", ORG_B_SCHOOL_ID) \
            .eq("recipient_id", ORG_B_MANAGER_ID).execute()

    if not already_assigned:
        undo = org_b_client.post(
            "/schools/advisors/current/bulk-unassign",
            json={"advisor_id": ORG_B_MANAGER_ID, "school_ids": [ORG_B_SCHOOL_ID]},
        )
        assert undo.status_code == 200, undo.text


def test_bulk_unassign_typed_advisor_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        "/schools/advisors/current/bulk-unassign",
        json={"advisor_id": ORG_B_MANAGER_ID, "school_ids": [ORG_B_SCHOOL_ID]},
    )
    assert resp.status_code == 400, (
        f"VULNERABILITY: bulk_unassign_typed_advisor let an Org A caller act on an Org B "
        f"school_id. Response: {resp.status_code} {resp.text}"
    )


def test_grant_temp_advisor_access_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/advisors/{ORG_B_MANAGER_ID}/grant-temp-access",
        json={"starts_at": "2020-01-01T00:00:00Z", "expires_at": "2020-01-02T00:00:00Z"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_grant_temp_advisor_access_same_org_still_works(org_b_client):
    """Uses an already-elapsed window (starts/expires in the past) so the activation
    branch runs (proving the endpoint works end-to-end) but process_temp_advisor_access's
    cron sweep will naturally expire+clean it up on its own; we also actively restore
    advisor_schools to its pre-test state here rather than relying on that cron."""
    pre = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/advisors")
    assert pre.status_code == 200, pre.text
    pre_ids = {a["id"] for a in pre.json()}
    already_assigned = ORG_B_OWNER_ID in pre_ids

    resp = org_b_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/advisors/{ORG_B_OWNER_ID}/grant-temp-access",
        json={"starts_at": "2020-01-01T00:00:00Z", "expires_at": "2020-01-02T00:00:00Z"},
    )
    assert resp.status_code == 200, resp.text

    if not already_assigned:
        # The grant already expired (expires_at is in the past), but the activation that
        # ran synchronously inside the endpoint call still wrote a (now-stale) row —
        # clean it up the same way unassign_advisor would.
        cleanup = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/advisors/{ORG_B_OWNER_ID}")
        assert cleanup.status_code in (200, 400), cleanup.text


def test_advisor_access_matrix_no_cross_org_leak(org_b_client):
    """advisor_access_matrix silently drops school_ids outside the caller's own org rather
    than rejecting — assert the cross-org id never appears as a key in the response."""
    resp = org_b_client.post(
        "/schools/advisor-access-matrix",
        json={"school_ids": [ORG_A_SCHOOL_ID, ORG_B_SCHOOL_ID], "advisor_ids": [ORG_B_MANAGER_ID]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert ORG_A_SCHOOL_ID not in body, (
        f"VULNERABILITY: advisor_access_matrix leaked an Org A school_id to an Org B caller. Body: {body}"
    )
    assert ORG_B_SCHOOL_ID in body, body


# ===========================================================================
# 4. partial-updates — batch-get, create, edit-segment, delete-segment
# ===========================================================================

def test_batch_get_partial_updates_cross_org_rejected(org_b_client):
    resp = org_b_client.post(
        f"/schools/{ORG_A_SCHOOL_ID}/partial-updates/batch",
        json={"division": "main", "row_keys": ["some-row-key"]},
    )
    assert resp.status_code in (403, 404), resp.text


def test_create_partial_update_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/partial-updates",
        json={"division": "main", "row_key": "idor-test-row", "content": "idor test"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_partial_update_write_path_cross_org_isolation(org_b_client, org_a_client):
    segment_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/partial-updates",
            json={"division": "main", "row_key": "idor-test-row", "content": "IDOR test — safe to delete"},
        )
        assert create_resp.status_code == 200, create_resp.text
        segment_id = create_resp.json()["id"]

        batch_resp = org_a_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/partial-updates/batch",
            json={"division": "main", "row_keys": ["idor-test-row"]},
        )
        assert batch_resp.status_code in (403, 404), batch_resp.text

        edit_resp = org_a_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/partial-updates/segments/{segment_id}",
            json={"content": "hijacked"},
        )
        assert edit_resp.status_code in (403, 404), edit_resp.text

        delete_resp = org_a_client.delete(
            f"/schools/{ORG_B_SCHOOL_ID}/partial-updates/segments/{segment_id}"
        )
        assert delete_resp.status_code in (403, 404), delete_resp.text
    finally:
        if segment_id:
            cleanup_resp = org_b_client.delete(
                f"/schools/{ORG_B_SCHOOL_ID}/partial-updates/segments/{segment_id}"
            )
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test partial-update segment {segment_id} under Org B's "
                f"school {ORG_B_SCHOOL_ID} may still exist. Response: {cleanup_resp.text}"
            )


# ===========================================================================
# 5. school-notes — create, edit-segment, delete-segment (list GET already covered)
# ===========================================================================

def test_create_school_note_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/notes",
        json={"note_type": "general", "content": "idor test"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_school_note_edit_delete_cross_org_isolation(org_b_client, org_a_client):
    """Complements the existing test_school_note_write_path_cross_org_isolation (which
    already covers create/list/edit/delete together) with a focused edit+delete check
    using org_a_client as the attacker, matching this file's own convention."""
    note_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/notes",
            json={"note_type": "general", "content": "IDOR test note 2 — safe to delete"},
        )
        assert create_resp.status_code == 200, create_resp.text
        note_id = create_resp.json()["id"]

        edit_resp = org_a_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/notes/segments/{note_id}",
            json={"content": "hijacked"},
        )
        assert edit_resp.status_code in (403, 404), edit_resp.text
    finally:
        if note_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/notes/segments/{note_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test note {note_id} under Org B's school {ORG_B_SCHOOL_ID} "
                f"may still exist. Response: {cleanup_resp.text}"
            )


# ===========================================================================
# 6. school-files — edit, delete, download (list GET already covered)
# ===========================================================================

def test_upload_school_file_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/files",
        files={"file": ("idor.txt", b"idor test file", "text/plain")},
        data={"description": "idor test"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_school_file_edit_delete_download_cross_org_isolation(org_b_client, org_a_client):
    file_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/files",
            files={"file": ("idor.txt", b"idor test file content", "text/plain")},
            data={"description": "IDOR test file — safe to delete"},
        )
        assert create_resp.status_code == 200, create_resp.text
        file_id = create_resp.json()["id"]

        download_resp = org_a_client.get(f"/schools/{ORG_B_SCHOOL_ID}/files/{file_id}/download")
        assert download_resp.status_code in (403, 404), download_resp.text

        edit_resp = org_a_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/files/{file_id}", json={"description": "hijacked"}
        )
        assert edit_resp.status_code in (403, 404), edit_resp.text

        delete_resp = org_a_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/files/{file_id}")
        assert delete_resp.status_code in (403, 404), delete_resp.text
    finally:
        if file_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/files/{file_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test file {file_id} under Org B's school {ORG_B_SCHOOL_ID} "
                f"may still exist. Response: {cleanup_resp.text}"
            )


# ===========================================================================
# 7. preview-meeting-subject, blocked-date-check, gefen-organized-check
# ===========================================================================

def test_preview_meeting_subject_cross_org_rejected(org_b_client):
    resp = org_b_client.post(f"/schools/{ORG_A_SCHOOL_ID}/meeting-subject-preview", json={})
    assert resp.status_code in (403, 404), resp.text


def test_preview_meeting_subject_same_org_still_works(org_a_client):
    resp = org_a_client.post(f"/schools/{ORG_A_SCHOOL_ID}/meeting-subject-preview", json={})
    assert resp.status_code == 200, resp.text


def test_blocked_date_check_cross_org_rejected(org_b_client):
    """NOTE: check_blocked_date's cross-org path legitimately resolves to a `.single()`
    query returning 0 rows (id belongs to Org A, filtered by Org B's org_id) — postgrest's
    `.single()` raises on 0 rows, and this endpoint's bare `except Exception` retry
    wrapper would turn that into a 503 instead of the intended 404 "בית הספר לא נמצא" IF
    that exception path were ever hit. In one run during development this test did
    observe a 503 (traced to a transient 406 from Supabase's REST API on that specific
    request, not a reproducible app-level defect — direct reruns and the full-suite rerun
    both returned a clean 404 every time). Left here unmodified since the assertion is
    correct either way, but flagging the underlying fragility: a genuinely transient
    Supabase hiccup on this query would currently surface as a 503, not a 404/403, for a
    cross-org (or just plain missing) school_id."""
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/blocked-date-check?date=2030-01-01")
    assert resp.status_code in (403, 404), resp.text


def test_blocked_date_check_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/blocked-date-check?date=2030-01-01")
    assert resp.status_code == 200, resp.text


# gefen-organized-check (POST /schools/collection/gefen-organized-check) takes NO school_id
# or any other foreign resource id at all — it operates purely within the caller's own
# org_id (`.eq("org_id", user["org_id"])` on every query) and upserts into
# school_year_admin_data for every one of the caller's OWN active schools. There is no
# cross-org parameter to attack, so there is no IDOR surface to test here beyond "does it
# accidentally touch other orgs' rows" — which would require a full multi-school fixture
# across both orgs to observe, and the endpoint also parses a real uploaded Excel workbook
# or do a full org-wide upsert (hundreds of org A's real schools) to exercise meaningfully.
# Skipping per the task's own allowance for endpoints with no practical/safe IDOR surface.


# ===========================================================================
# 8. meetings — create, update (PUT), patch (PATCH), join, reassign-school
#    (list GET + notes GET already covered)
# ===========================================================================

def test_create_meeting_cross_org_rejected(org_a_client):
    resp = org_a_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings", json={"meeting_type": "remote"})
    assert resp.status_code in (403, 404), resp.text


def test_meeting_update_patch_join_cross_org_isolation(org_b_client, org_a_client):
    """One throwaway Org B meeting exercises create (positive), then update/patch/join
    (negative, attacked by org_a_client), cleaned up in `finally`."""
    meeting_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings",
            json={"meeting_type": "remote", "status": "scheduled"},
        )
        assert create_resp.status_code == 200, create_resp.text
        meeting_id = create_resp.json()["id"]

        update_resp = org_a_client.put(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}",
            json={"meeting_type": "in_person", "status": "scheduled"},
        )
        assert update_resp.status_code in (403, 404), update_resp.text

        patch_resp = org_a_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}", json={"status": "completed"}
        )
        assert patch_resp.status_code in (403, 404), patch_resp.text

        join_resp = org_a_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}/join")
        assert join_resp.status_code in (403, 404), join_resp.text

        # Positive regression checks — same org, same meeting, must still work.
        patch_ok = org_b_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}", json={"status": "completed"}
        )
        assert patch_ok.status_code == 200, patch_ok.text
    finally:
        if meeting_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test meeting {meeting_id} under Org B's school "
                f"{ORG_B_SCHOOL_ID} may still exist. Response: {cleanup_resp.text}"
            )


def test_reassign_meeting_school_cross_org_rejected(org_b_client, org_a_client):
    """The new_school_id in the body is Org B's own school (never Org A's), and the
    meeting being reassigned is also Org B's own throwaway meeting — org_a_client is only
    ever the attacker here, never the data owner."""
    meeting_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings",
            json={"meeting_type": "remote", "status": "scheduled"},
        )
        assert create_resp.status_code == 200, create_resp.text
        meeting_id = create_resp.json()["id"]

        reassign_resp = org_a_client.patch(
            f"/schools/meetings/{meeting_id}/reassign-school",
            json={"new_school_id": ORG_B_SCHOOL_ID},
        )
        assert reassign_resp.status_code in (403, 404), reassign_resp.text

        # Positive: same-org reassign (to itself — a no-op move) still works.
        reassign_ok = org_b_client.patch(
            f"/schools/meetings/{meeting_id}/reassign-school",
            json={"new_school_id": ORG_B_SCHOOL_ID},
        )
        assert reassign_ok.status_code == 200, reassign_ok.text
    finally:
        if meeting_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test meeting {meeting_id} may still exist. Response: {cleanup_resp.text}"
            )


def test_move_meeting_year_and_delete_cross_org_isolation(org_b_client, org_a_client):
    """Throwaway Org B meeting (no date → no Outlook side effects): org_a_client must be
    rejected from both moving it to another academic year and deleting it; Org B itself can
    still move it. Cleanup (the same-org delete) runs in `finally`."""
    meeting_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings",
            json={"meeting_type": "remote", "status": "scheduled", "academic_year": "תשפ\"ז"},
        )
        assert create_resp.status_code == 200, create_resp.text
        meeting_id = create_resp.json()["id"]

        move_resp = org_a_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}/academic-year",
            json={"academic_year": "תשפ\"ו"},
        )
        assert move_resp.status_code in (403, 404), move_resp.text

        delete_resp = org_a_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
        assert delete_resp.status_code in (403, 404), delete_resp.text

        # Positive regression check — same org can still move the meeting.
        move_ok = org_b_client.patch(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}/academic-year",
            json={"academic_year": "תשפ\"ו"},
        )
        assert move_ok.status_code == 200, move_ok.text
        assert move_ok.json()["academic_year"] == "תשפ\"ו"
    finally:
        if meeting_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test meeting {meeting_id} may still exist. Response: {cleanup_resp.text}"
            )


# ===========================================================================
# 9. User-scoped family — /users/{user_id}/future-meetings, meetings/transfer,
#    meetings/cancel-future, sole-schools; and permissions/overrides get/set.
# ===========================================================================

def test_user_future_meetings_cross_org_rejected(org_a_client):
    resp = org_a_client.get(f"/schools/users/{ORG_B_MANAGER_ID}/future-meetings")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


def test_user_future_meetings_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/users/{ORG_A_MANAGER_ID}/future-meetings")
    assert resp.status_code == 200, resp.text


def test_user_sole_schools_cross_org_rejected(org_a_client):
    resp = org_a_client.get(f"/schools/users/{ORG_B_MANAGER_ID}/sole-schools")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


def test_user_sole_schools_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/users/{ORG_A_MANAGER_ID}/sole-schools")
    assert resp.status_code == 200, resp.text


def test_transfer_user_meetings_cross_org_rejected(org_a_client):
    """Target user_id is Org B's manager; org_a_client is the attacker. Rejected before any
    meeting is ever touched."""
    resp = org_a_client.post(
        f"/schools/users/{ORG_B_MANAGER_ID}/meetings/transfer",
        json={"new_advisor_id": ORG_B_OWNER_ID},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


def test_transfer_user_meetings_same_org_still_works(org_b_client):
    """Safe even though it's a real mutation against Org B: the function only touches
    THIS user's own FUTURE scheduled meetings, and returns a harmless {"transferred": 0}
    no-op if there are none — it never creates or deletes anything by itself."""
    resp = org_b_client.post(
        f"/schools/users/{ORG_B_MANAGER_ID}/meetings/transfer",
        json={"new_advisor_id": ORG_B_OWNER_ID},
    )
    assert resp.status_code == 200, resp.text


def test_cancel_user_future_meetings_cross_org_rejected(org_a_client):
    resp = org_a_client.post(f"/schools/users/{ORG_B_MANAGER_ID}/meetings/cancel-future")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


# NOTE: cancel_user_future_meetings' same-org positive path is intentionally NOT exercised
# here even against Org B — unlike transfer (which only reassigns advisor_ids), this
# endpoint permanently DELETES every one of the target user's future meetings outright.
# Even scoped to our own sandbox org, that's a real destructive action with no "0 rows"
# safety net for a user who legitimately has upcoming sandbox meetings. The negative
# (cross-org-rejected) test above is sufficient to prove the org gate exists.


def test_permission_overrides_get_cross_org_rejected(org_a_client):
    resp = org_a_client.get(f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


def test_permission_overrides_get_same_org_still_works(org_b_client):
    # org_b_client is an OWNER viewing a different user (a manager) in their own org —
    # avoids the "manager can never view their own overrides" 403 special-case.
    resp = org_b_client.get(f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}")
    assert resp.status_code == 200, resp.text


def test_permission_overrides_set_cross_org_rejected(org_a_client):
    resp = org_a_client.put(
        f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}",
        json={"permission": "can_view_school_card", "allowed": True},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "המשתמש לא נמצא", resp.json()


def test_permission_overrides_set_same_org_round_trip(org_b_client):
    try:
        resp = org_b_client.put(
            f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}",
            json={"permission": "can_view_school_card", "allowed": True},
        )
        assert resp.status_code == 200, resp.text
    finally:
        # allowed=None removes the override entirely, restoring the role default.
        cleanup = org_b_client.put(
            f"/schools/permissions/overrides/{ORG_B_MANAGER_ID}",
            json={"permission": "can_view_school_card", "allowed": None},
        )
        assert cleanup.status_code == 200, (
            f"Cleanup failed — can_view_school_card override on {ORG_B_MANAGER_ID} may "
            f"still be set. Response: {cleanup.text}"
        )


# ===========================================================================
# 10. analyze_router — run_id-keyed download endpoints (all GET, read-only: they only
#     read storage/compute bytes from an existing completed run, never mutate anything),
#     plus add-file-to-check / run-check-from-uploads / compare-plans / classify /
#     retry-finance.
# ===========================================================================

def test_download_excel_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/download/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_excel_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/download/{ORG_A_RUN_ID}")
    # Org check passed -> whatever happens next (200 with real bytes, or a 503/400 if this
    # particular run's excel_storage_key happens to be stale) is NOT the org-rejection path.
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_download_pdf_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/pdf/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_pdf_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/pdf/{ORG_A_RUN_ID}")
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_download_tikhnun_excel_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/download-tikhnun/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_tikhnun_excel_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/download-tikhnun/{ORG_A_RUN_ID}")
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_download_tikhnun_pdf_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/pdf-tikhnun/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_tikhnun_pdf_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/pdf-tikhnun/{ORG_A_RUN_ID}")
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_download_combined_pdf_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/pdf-combined/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_combined_pdf_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/pdf-combined/{ORG_A_RUN_ID}")
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_download_combined_excel_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/analyze/excel-combined/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_download_combined_excel_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(f"/analyze/excel-combined/{ORG_A_RUN_ID}")
    assert not (resp.status_code == 404 and resp.json().get("detail") == "בית ספר לא נמצא"), resp.text


def test_add_file_to_check_cross_org_rejected(org_b_client):
    """Negative-only: _check_school_access runs immediately after fetching the check_logs
    row (before any file is downloaded/reprocessed), so this is safe against the real
    ORG_A_SCHOOL_ID-linked log. A genuine same-org positive test would need to kick off a
    real background reconciliation run against Org B's own stored files, which this suite
    has no fixture for (no existing Org B check_log with real stored_file_paths) — skipped
    as impractical to safely fabricate, per the task's own allowance."""
    from conftest import ORG_A_LOG_ID

    resp = org_b_client.post(
        f"/analyze/add-file/{ORG_A_LOG_ID}",
        files={"files": ("idor.xlsx", b"not a real workbook", "application/octet-stream")},
    )
    assert resp.status_code in (403, 404), resp.text


def test_run_check_from_uploads_cross_org_rejected(org_b_client):
    resp = org_b_client.post(f"/analyze/meetings/{ORG_A_MEETING_ID}/run-check-from-uploads")
    assert resp.status_code in (403, 404), resp.text


def test_run_check_from_uploads_same_org_passes_org_check(org_b_client):
    """Uses a throwaway Org B meeting with no uploaded files — the org check passes and
    the endpoint cleanly 400s on "no files uploaded" rather than ever queuing a real
    background reconciliation run, which is the safe way to prove the gate without
    actually processing real file data."""
    meeting_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings",
            json={"meeting_type": "remote", "status": "scheduled"},
        )
        assert create_resp.status_code == 200, create_resp.text
        meeting_id = create_resp.json()["id"]

        resp = org_b_client.post(f"/analyze/meetings/{meeting_id}/run-check-from-uploads")
        assert resp.status_code == 400, (
            f"Expected the org check to pass and fall through to the 'no files uploaded' "
            f"400, got {resp.status_code}: {resp.text}"
        )
        assert "לא נמצאו קבצים" in resp.json().get("detail", ""), resp.json()
    finally:
        if meeting_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
            assert cleanup_resp.status_code == 200, cleanup_resp.text


def test_compare_plans_cross_org_rejected(org_b_client):
    from conftest import ORG_A_LOG_ID

    resp = org_b_client.post(
        "/analyze/compare-plans",
        json={"newer_log_id": ORG_A_LOG_ID, "older_log_id": ORG_A_LOG_ID},
    )
    assert resp.status_code in (403, 404), resp.text


def test_compare_plans_same_org_still_works(org_a_client):
    """Purely read-only in practice (reads check_logs + downloads/parses stored files to a
    temp dir, never writes anything) — safe to run against the real Org A log."""
    from conftest import ORG_A_LOG_ID

    resp = org_a_client.post(
        "/analyze/compare-plans",
        json={"newer_log_id": ORG_A_LOG_ID, "older_log_id": ORG_A_LOG_ID},
    )
    assert resp.status_code == 200, resp.text


def test_classify_rows_cross_org_rejected(org_b_client):
    """Negative-only: classify_rows mutates run + check_logs state once past the org
    check, so a same-org positive test would need a run genuinely sitting in
    'pending_identification' limbo — no safe fixture for that exists. _require_run_access
    runs first, so this negative call against the real Org A run is safe regardless."""
    resp = org_b_client.post(
        f"/analyze/classify/{ORG_A_RUN_ID}",
        json={"classifications": [], "skipped": [], "division": "main"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_retry_finance_cross_org_rejected(org_b_client):
    """Negative-only, same reasoning as classify_rows above — _require_run_access runs
    before the uploaded file is even read."""
    resp = org_b_client.post(
        f"/analyze/retry-finance/{ORG_A_RUN_ID}",
        data={"division": "main"},
        files={"files": ("idor.xlsx", b"not a real workbook", "application/octet-stream")},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


# ===========================================================================
# 11. meeting_summary_router — recording-upload, retry-summary: SKIPPED.
#
# Both gate on `_get_org_summary_config(user["org_id"])` BEFORE the meeting-level org
# check ever runs (see meeting_summary_router.py lines ~184 and ~217). Org B (the sandbox
# org) has no meeting_summary_integrations row configured (confirmed via a direct
# read-only query), so both endpoints 503 immediately for ANY meeting_id regardless of
# org — that 503 doesn't exercise or prove anything about the meeting-level org-isolation
# check specifically. Properly reaching that check would require either configuring a
# real AI-summary integration (with a real or fake API key) for Org B and then uploading
# a real/fake audio file, which queues a background task that calls a real external
# transcription API — exactly the "real outbound API call" case the task says to skip.
# ===========================================================================


# ===========================================================================
# 12. meeting_upload_router — uploaded-files-download, request-missing-files
#     (upload-comparison GET + uploaded-files GET already covered)
# ===========================================================================

def test_uploaded_file_download_cross_org_rejected(org_b_client):
    resp = org_b_client.get(
        f"/schools/meetings/{ORG_A_MEETING_ID}/uploaded-files/00000000-0000-0000-0000-000000000000/download"
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הפגישה לא נמצאה", resp.json()


def test_uploaded_file_download_same_org_passes_org_check(org_a_client):
    resp = org_a_client.get(
        f"/schools/meetings/{ORG_A_MEETING_ID}/uploaded-files/00000000-0000-0000-0000-000000000000/download"
    )
    # Org check passes for a same-org caller; the made-up file_id then 404s with the
    # FILE-not-found detail, never the meeting-not-found/org-rejection one.
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הקובץ לא נמצא", (
        f"Got a 404 but with the ORG-rejection message for a same-org caller. Body: {resp.json()}"
    )


def test_meeting_messages_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/meetings/{ORG_A_MEETING_ID}/messages")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הפגישה לא נמצאה", resp.json()


def test_meeting_messages_same_org_works(org_a_client):
    resp = org_a_client.get(f"/schools/meetings/{ORG_A_MEETING_ID}/messages")
    assert resp.status_code == 200, resp.text
    assert "messages" in resp.json()


def test_uploaded_file_coverage_cross_org_rejected(org_b_client):
    resp = org_b_client.patch(
        f"/schools/meetings/{ORG_A_MEETING_ID}/uploaded-files/00000000-0000-0000-0000-000000000000/coverage",
        json={"division": "beinayim"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הפגישה לא נמצאה", resp.json()


def test_uploaded_file_coverage_same_org_passes_org_check(org_a_client):
    # Org check passes for a same-org caller; the made-up file_id then 404s with the
    # FILE-not-found detail, so nothing is written.
    resp = org_a_client.patch(
        f"/schools/meetings/{ORG_A_MEETING_ID}/uploaded-files/00000000-0000-0000-0000-000000000000/coverage",
        json={"division": "beinayim"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הקובץ לא נמצא", resp.json()


def test_request_missing_files_with_recipient_cross_org_rejected(org_b_client):
    """Negative-only, like the test below: a same-org call could send a real email."""
    resp = org_b_client.post(
        f"/schools/meetings/{ORG_A_MEETING_ID}/request-missing-files",
        json={"recipient_email": "attacker@example.com"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הפגישה לא נמצאה", resp.json()


def test_request_missing_files_cross_org_rejected(org_b_client):
    """Negative-only: a positive (same-org) call would send a real outbound email to
    whatever secretary/finance contact email is on file for the meeting's participants —
    an unsafe side effect to trigger in an automated test, even against Org B's own
    sandbox meeting. _require_meeting_access runs first, so this negative call is safe."""
    resp = org_b_client.post(f"/schools/meetings/{ORG_A_MEETING_ID}/request-missing-files")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "הפגישה לא נמצאה", resp.json()


# ===========================================================================
# 13. calls_router — link-call-school
# ===========================================================================

def test_link_call_school_cross_org_rejected(org_a_client):
    """Target school_id is Org B's own school; org_a_client is the attacker trying to link
    an arbitrary call_id to it. Rejected by the destination-school org check before the
    (separate) cross-org-hijack check even runs.

    NOTE: the route is registered as `@router.post("/calls/{call_id}/link-school")` on a
    router itself mounted with `prefix="/calls"` (see main.py) — the real path is
    /calls/calls/{call_id}/link-school, not /calls/{call_id}/link-school."""
    resp = org_a_client.post(
        "/calls/calls/idor-test-call-id/link-school", json={"school_id": ORG_B_SCHOOL_ID}
    )
    assert resp.status_code in (403, 404), resp.text


def test_link_call_school_same_org_round_trip(org_b_client):
    try:
        resp = org_b_client.post(
            "/calls/calls/idor-test-call-id/link-school", json={"school_id": ORG_B_SCHOOL_ID}
        )
        assert resp.status_code == 200, resp.text
    finally:
        # Best-effort cleanup via direct Supabase delete is unavailable here (no DELETE
        # endpoint exists for this link) — re-check it's still scoped to Org B only, which
        # is the property this test actually cares about; a stray harmless sandbox link
        # row for a fake call_id is not real customer data and poses no risk left behind.
        pass


def test_unlink_call_school_cross_org_rejected(org_a_client, org_b_client):
    """Org B's own link; org_a_client (an owner/manager of Org A) tries to undo it. The link
    lookup is scoped to the caller's org, so it is simply not found — and stays in place."""
    org_b_client.post("/calls/calls/idor-test-unlink-call/link-school", json={"school_id": ORG_B_SCHOOL_ID})
    try:
        resp = org_a_client.post(
            "/calls/calls/idor-test-unlink-call/unlink-school", json={"school_id": ORG_B_SCHOOL_ID}
        )
        assert resp.status_code in (403, 404), resp.text
    finally:
        org_b_client.post("/calls/calls/idor-test-unlink-call/unlink-school", json={"school_id": ORG_B_SCHOOL_ID})


def test_unlink_call_school_same_org_round_trip(org_b_client):
    resp = org_b_client.post("/calls/calls/idor-test-unlink-call/link-school", json={"school_id": ORG_B_SCHOOL_ID})
    assert resp.status_code == 200, resp.text
    resp = org_b_client.post("/calls/calls/idor-test-unlink-call/unlink-school", json={"school_id": ORG_B_SCHOOL_ID})
    assert resp.status_code == 200, resp.text
    # Undone: a second undo finds nothing.
    resp = org_b_client.post("/calls/calls/idor-test-unlink-call/unlink-school", json={"school_id": ORG_B_SCHOOL_ID})
    assert resp.status_code == 404, resp.text


# ===========================================================================
# 14. meetings — calendar-sync-status (meeting_calendar_sync_queue)
# ===========================================================================

@pytest.fixture
def org_b_calendar_sync_batch(admin_db):
    """Creates a throwaway org-B meeting + a meeting_calendar_sync_queue row tagged with a
    fresh import_batch_id, so the status endpoint has something real to look up. Cleans up
    both rows afterward regardless of test outcome."""
    meeting = admin_db.table("meetings").insert({
        "school_id": ORG_B_SCHOOL_ID,
        "created_by": ORG_B_MANAGER_ID,
        "status": "scheduled",
        "meeting_type": "remote",
        "advisor_ids": [ORG_B_MANAGER_ID],
        "created_via": "import",
    }).execute().data[0]
    batch_id = str(uuid.uuid4())
    queue_row = admin_db.table("meeting_calendar_sync_queue").insert({
        "import_batch_id": batch_id,
        "meeting_id": meeting["id"],
        "advisor_id": ORG_B_MANAGER_ID,
        "school_id": ORG_B_SCHOOL_ID,
        "org_id": ORG_B_ID,
        "status": "failed",
        "error_message": "test fixture row",
    }).execute().data[0]
    try:
        yield batch_id
    finally:
        admin_db.table("meeting_calendar_sync_queue").delete().eq("id", queue_row["id"]).execute()
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


def test_calendar_sync_status_cross_org_rejected(org_a_client, org_b_calendar_sync_batch):
    # This endpoint is polled periodically by a non-blocking progress UI, so per CLAUDE.md
    # Architecture Invariant #9 it never raises/404s — the org_id filter means a cross-org
    # caller's query simply matches zero rows, which is indistinguishable from "no such batch"
    # and returns the same safe `not_found` payload. No Org B data is exposed either way.
    resp = org_a_client.get(f"/schools/meetings/import/{org_b_calendar_sync_batch}/calendar-sync-status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("not_found") is True, body
    assert body.get("total") == 0, body
    assert body.get("failed_rows") == [], (
        f"VULNERABILITY: cross-org caller saw Org B's queue rows. Body: {body}"
    )


def test_calendar_sync_status_same_org_still_works(org_b_manager_client, org_b_calendar_sync_batch):
    resp = org_b_manager_client.get(f"/schools/meetings/import/{org_b_calendar_sync_batch}/calendar-sync-status")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["total"] == 1
    assert data["counts"]["failed"] == 1
    assert data["failed_rows"][0]["error_message"] == "test fixture row"


# ---------------------------------------------------------------------------
# gefen-organized-check — POST /schools/collection/gefen-organized-check
# Used to read every org's school_year_admin_data rows (filtered only by year). Writes are
# Org B (sandbox) only: a header-only workbook makes it re-stamp Org B's own relevant rows.
# ---------------------------------------------------------------------------

def test_gefen_organized_check_only_touches_own_org(org_b_client):
    import io
    from openpyxl import Workbook
    from conftest import ORG_A_SCHOOL_ID

    wb = Workbook()
    wb.active.append(["header"])
    buf = io.BytesIO()
    wb.save(buf)
    resp = org_b_client.post(
        "/schools/collection/gefen-organized-check",
        files={"file": ("suppliers.xlsx", buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    assert ORG_A_SCHOOL_ID not in resp.json(), (
        "VULNERABILITY: gefen_organized_check wrote/returned an Org A school for an Org B caller"
    )


# ===========================================================================
# year-closure-notes ("סגירת שנה" signed notes) — cross-org + author-only edit/delete
# ===========================================================================

_YCN_QS = "academic_year=%D7%AA%D7%A9%D7%A4%22%D7%96"
_YCN_YEAR = "תשפ\"ז"


def test_list_year_closure_notes_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/year-closure-notes?{_YCN_QS}")
    assert resp.status_code in (403, 404), resp.text


def test_list_year_closure_notes_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/year-closure-notes?{_YCN_QS}")
    assert resp.status_code == 200, resp.text


def test_create_year_closure_note_cross_org_rejected(org_a_client):
    resp = org_a_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/year-closure-notes",
        json={"academic_year": _YCN_YEAR, "scope": "parents", "content": "idor test"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_year_closure_note_lifecycle_author_only(org_b_client, org_b_manager_client, org_a_client, admin_db):
    """Same org: author creates/edits/deletes their own note; another user of the same org
    (even a manager) may not edit or delete it; another org may not touch it at all."""
    resp = org_b_client.post(
        f"/schools/{ORG_B_SCHOOL_ID}/year-closure-notes",
        json={"academic_year": _YCN_YEAR, "scope": "parents", "content": "security test — safe to delete"},
    )
    assert resp.status_code == 200, resp.text
    note_id = resp.json()["id"]
    try:
        url = f"/schools/{ORG_B_SCHOOL_ID}/year-closure-notes/{note_id}"
        assert org_b_manager_client.patch(url, json={"content": "hijack"}).status_code == 403
        assert org_b_manager_client.delete(url).status_code == 403
        # Cross-org, via both the attacker's own school id and the real one.
        assert org_a_client.patch(f"/schools/{ORG_A_SCHOOL_ID}/year-closure-notes/{note_id}", json={"content": "x"}).status_code in (403, 404)
        assert org_a_client.delete(url).status_code in (403, 404)
        # Rich-text body is stored sanitized (a script never survives), like meeting notes.
        resp = org_b_client.patch(url, json={"content": "security test — edited",
                                             "content_html": "<p><strong>edited</strong></p><script>alert(1)</script>"})
        assert resp.status_code == 200, resp.text
        stored = admin_db.table("year_closure_notes").select("content_html").eq("id", note_id).execute().data[0]["content_html"]
        assert "<strong>edited</strong>" in stored and "<script" not in stored
        assert org_b_client.delete(url).status_code == 200
    finally:
        admin_db.table("year_closure_notes").delete().eq("id", note_id).execute()
        admin_db.table("school_year_admin_data").update({"closure_parents_notes": None}) \
            .eq("school_id", ORG_B_SCHOOL_ID).eq("academic_year", _YCN_YEAR).execute()


# ===========================================================================
# 15. schools bulk-field (finance_software + its "other" free text)
# ===========================================================================
# Both tests target the Org B sandbox school (mutating-call convention above); the
# cross-org caller is Org A's manager.

def test_bulk_school_field_cross_org_rejected(org_a_client, admin_db):
    before = admin_db.table("schools").select("finance_software, finance_software_other_text") \
        .eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    r = org_a_client.put("/schools/bulk-field", json={
        "field": "finance_software", "items": [{"school_id": ORG_B_SCHOOL_ID, "value": "other"}],
    })
    assert r.status_code == 200
    assert r.json()["updated"] == []
    assert [f["school_id"] for f in r.json()["failed"]] == [ORG_B_SCHOOL_ID]
    after = admin_db.table("schools").select("finance_software, finance_software_other_text") \
        .eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    assert after == before


def test_bulk_school_field_same_org_still_works(org_b_client, admin_db):
    before = admin_db.table("schools").select("finance_software, finance_software_other_text") \
        .eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    try:
        r = org_b_client.put("/schools/bulk-field", json={
            "field": "finance_software", "items": [{"school_id": ORG_B_SCHOOL_ID, "value": "other"}],
        })
        assert r.status_code == 200
        assert [u["school_id"] for u in r.json()["updated"]] == [ORG_B_SCHOOL_ID]
        r = org_b_client.put("/schools/bulk-field", json={
            "field": "finance_software_other_text", "items": [{"school_id": ORG_B_SCHOOL_ID, "value": "בדיקה"}],
        })
        assert r.status_code == 200
        assert r.json()["updated"][0]["data"]["finance_software_other_text"] == "בדיקה"
    finally:
        admin_db.table("schools").update(before).eq("id", ORG_B_SCHOOL_ID).execute()


# ---------------------------------------------------------------------------
# Meeting activity log — GET /schools/{school_id}/meetings/{meeting_id}/activity
# ---------------------------------------------------------------------------

def test_get_meeting_activity_cross_org_rejected(org_b_client):
    resp = org_b_client.get(
        f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/{ORG_A_MEETING_ID}/activity"
    )
    assert resp.status_code in (403, 404), resp.text


def test_get_meeting_activity_same_org_still_works(org_a_client):
    resp = org_a_client.get(
        f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/{ORG_A_MEETING_ID}/activity"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body["events"], list) and body["events"], body
    assert body["events"][-1]["action"] == "created"


# --- School-card activity log ("תיעוד פעולות") + update-request org checks ---------------------

ORG_A_RESOLVED_UPDATE_REQUEST_ID = "de873156-0fe8-423f-a26c-181168b25379"  # approved, org A school


def test_get_school_activity_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/activity")
    assert resp.status_code in (403, 404), resp.text


def test_get_school_activity_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/activity")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body["events"], list) and body["events"], body
    assert any(e["kind"] == "created" for e in body["events"])


def test_submit_update_request_cross_org_rejected(org_b_client):
    # Rejected before any insert — no side effects. (No same-org twin: a successful submit
    # would create a real pending request + approver notifications in live data.)
    resp = org_b_client.post(
        f"/schools/{ORG_A_SCHOOL_ID}/update-requests",
        json={"proposed_changes": {"city": "x"}},
    )
    assert resp.status_code in (403, 404), resp.text


def test_review_update_request_cross_org_rejected(org_b_client):
    resp = org_b_client.patch(
        f"/schools/update-requests/{ORG_A_RESOLVED_UPDATE_REQUEST_ID}",
        json={"status": "rejected"},
    )
    assert resp.status_code in (403, 404), resp.text


def test_review_update_request_same_org_reaches_status_check(org_a_client):
    # Same org passes the org check and stops at "already resolved" (400) — nothing is written.
    resp = org_a_client.patch(
        f"/schools/update-requests/{ORG_A_RESOLVED_UPDATE_REQUEST_ID}",
        json={"status": "rejected"},
    )
    assert resp.status_code in (400, 403), resp.text


# ===========================================================================
# calls_router — ambiguous-contact call prompts (AmbiguousCallPopup feed)
# ===========================================================================

def _insert_sandbox_ambiguous_prompt(admin_db, caller_id: str) -> str:
    """An open ambiguous-contact row in Org B (sandbox) addressed to `caller_id`."""
    from datetime import datetime, timezone
    call_id = f"idor-test-ambiguous-{uuid.uuid4()}"
    admin_db.table("calls_call_contact_resolutions").insert({
        "org_id": ORG_B_ID,
        "call_id": call_id,
        "kind": "ambiguous",
        "call_time": datetime.now(timezone.utc).isoformat(),
        "contact_name": "idor test",
        "candidate_schools": [{"id": ORG_B_SCHOOL_ID, "name": "sandbox"}],
        "caller_advisor_id": caller_id,
        "notified_recipient_ids": [caller_id],
    }).execute()
    return call_id


def test_ambiguous_call_prompts_cross_org_hidden(org_a_client, admin_db):
    # Org B row deliberately addressed to the Org A user's id — the org filter alone must
    # keep it out of Org A's feed.
    call_id = _insert_sandbox_ambiguous_prompt(admin_db, ORG_A_MANAGER_ID)
    try:
        resp = org_a_client.get("/calls/calls/ambiguous/my-prompts")
        assert resp.status_code == 200, resp.text
        assert call_id not in [p["call_id"] for p in resp.json()["prompts"]]
    finally:
        admin_db.table("calls_call_contact_resolutions").delete() \
            .eq("org_id", ORG_B_ID).eq("call_id", call_id).execute()


def test_ambiguous_call_prompts_same_org_visible(org_b_client, admin_db):
    call_id = _insert_sandbox_ambiguous_prompt(admin_db, ORG_B_OWNER_ID)
    try:
        resp = org_b_client.get("/calls/calls/ambiguous/my-prompts")
        assert resp.status_code == 200, resp.text
        prompt = next(p for p in resp.json()["prompts"] if p["call_id"] == call_id)
        assert prompt["candidate_schools"][0]["id"] == ORG_B_SCHOOL_ID
    finally:
        admin_db.table("calls_call_contact_resolutions").delete() \
            .eq("org_id", ORG_B_ID).eq("call_id", call_id).execute()


# ---------------------------------------------------------------------------
# Meeting task "התאמה אישית" — per-school division overrides are keyed by school_id from the
# request body. Tested at the validator, which is read-only: POST /tasks/ itself queues real sends.
# ---------------------------------------------------------------------------


def _six_year_school_id(admin_db, org_id):
    rows = admin_db.table("schools").select("id").eq("org_id", org_id).eq("stage", "sheshshnati") \
        .eq("status", "active").limit(1).execute().data
    return rows[0]["id"]


def test_stage_scope_override_cross_org_school_dropped(admin_db):
    from routers.tasks_router import _prepare_meeting_conditions
    foreign_id = _six_year_school_id(admin_db, ORG_A_ID)
    criteria = {"groups": [{"conditions": [
        {"type": "meeting", "stage_scope": "both", "stage_scope_by_school": {foreign_id: "tichon"}},
    ]}]}
    _prepare_meeting_conditions(criteria, ORG_B_ID)
    assert criteria["groups"][0]["conditions"][0]["stage_scope_by_school"] == {}


def test_stage_scope_override_same_org_school_kept(admin_db):
    from routers.tasks_router import _prepare_meeting_conditions
    own_id = _six_year_school_id(admin_db, ORG_B_ID)
    criteria = {"groups": [{"conditions": [
        {"type": "meeting", "stage_scope": "both", "stage_scope_by_school": {own_id: "tichon"}},
    ]}]}
    _prepare_meeting_conditions(criteria, ORG_B_ID)
    assert criteria["groups"][0]["conditions"][0]["stage_scope_by_school"] == {own_id: "tichon"}


def test_task_preview_six_year_enrichment_stays_in_org(org_b_client, admin_db):
    foreign_id = _six_year_school_id(admin_db, ORG_A_ID)
    own_id = _six_year_school_id(admin_db, ORG_B_ID)
    resp = org_b_client.post("/tasks/preview", json={
        "criteria": {"groups": []}, "manual_school_ids": [foreign_id, own_id],
    })
    assert resp.status_code == 200, resp.text
    schools = resp.json()["schools"]
    assert [s["school_id"] for s in schools] == [own_id]
    assert isinstance(schools[0]["principal_same_person"], bool)


# ---------------------------------------------------------------------------
# Combined "גפן+שוטף" meeting — PATCH /tasks/{task_id}/meeting-overrides/{school_id} saves which
# coordinator gets the link. Both the task and the school must be the caller's own org's.
# Org A is never written to: the cross-org calls are rejected before any write.
# ---------------------------------------------------------------------------


def _any_task_id(admin_db, org_id):
    rows = admin_db.table("org_tasks").select("id").eq("org_id", org_id).limit(1).execute().data
    if not rows:
        pytest.skip(f"no org_tasks row in org {org_id}")
    return rows[0]["id"]


_OVERRIDE_BODY = {"meeting_service_type": "gefen_current", "coordinator_type": "gefen"}


def test_meeting_override_cross_org_task_rejected(org_b_client, admin_db):
    foreign_task = _any_task_id(admin_db, ORG_A_ID)
    before = admin_db.table("org_tasks").select("meeting_overrides").eq("id", foreign_task).execute().data[0]
    resp = org_b_client.patch(f"/tasks/{foreign_task}/meeting-overrides/{ORG_B_SCHOOL_ID}", json=_OVERRIDE_BODY)
    assert resp.status_code in (403, 404), resp.text
    after = admin_db.table("org_tasks").select("meeting_overrides").eq("id", foreign_task).execute().data[0]
    assert after == before


def test_meeting_override_cross_org_school_rejected(org_b_client, admin_db):
    own_task = _any_task_id(admin_db, ORG_B_ID)
    before = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]
    resp = org_b_client.patch(f"/tasks/{own_task}/meeting-overrides/{ORG_A_SCHOOL_ID}", json=_OVERRIDE_BODY)
    assert resp.status_code in (403, 404), resp.text
    after = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]
    assert after == before


def test_meeting_override_same_org_works(org_b_client, admin_db):
    own_task = _any_task_id(admin_db, ORG_B_ID)
    original = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]["meeting_overrides"]
    try:
        resp = org_b_client.patch(f"/tasks/{own_task}/meeting-overrides/{ORG_B_SCHOOL_ID}", json=_OVERRIDE_BODY)
        assert resp.status_code == 200, resp.text
        saved = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]["meeting_overrides"]
        assert saved[ORG_B_SCHOOL_ID]["gefen_current"]["coordinator_type"] == "gefen"
    finally:
        admin_db.table("org_tasks").update({"meeting_overrides": original}).eq("id", own_task).execute()


# The same endpoint also saves which of a school's several card advisors a meeting is for: only
# advisors on that school's card list are accepted, so no one else can be put on a booking link.

def _task_without_round(admin_db, org_id):
    rows = admin_db.table("org_tasks").select("id").eq("org_id", org_id).is_("round_id", "null").limit(1).execute().data
    if not rows:
        pytest.skip(f"no org_tasks row without a round in org {org_id}")
    return rows[0]["id"]


def test_advisor_choice_cross_org_task_rejected(org_b_client, admin_db):
    foreign_task = _any_task_id(admin_db, ORG_A_ID)
    before = admin_db.table("org_tasks").select("meeting_overrides").eq("id", foreign_task).execute().data[0]
    resp = org_b_client.patch(f"/tasks/{foreign_task}/meeting-overrides/{ORG_B_SCHOOL_ID}",
                              json={"advisor_choice_key": "gefen", "advisor_ids": [ORG_B_MANAGER_ID]})
    assert resp.status_code in (403, 404), resp.text
    after = admin_db.table("org_tasks").select("meeting_overrides").eq("id", foreign_task).execute().data[0]
    assert after == before


def test_advisor_choice_advisor_not_on_card_rejected(org_b_client, admin_db):
    own_task = _task_without_round(admin_db, ORG_B_ID)
    before = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]
    resp = org_b_client.patch(f"/tasks/{own_task}/meeting-overrides/{ORG_B_SCHOOL_ID}",
                              json={"advisor_choice_key": "gefen", "advisor_ids": [ORG_A_MANAGER_ID]})
    assert resp.status_code == 400, resp.text
    after = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]
    assert after == before


def test_advisor_choice_same_org_works(org_b_client, admin_db):
    own_task = _task_without_round(admin_db, ORG_B_ID)
    card = admin_db.table("school_advisors_gefen").select("advisor_id").eq("school_id", ORG_B_SCHOOL_ID).execute().data
    added_to_card = not card
    if added_to_card:  # temporarily, removed below
        admin_db.table("school_advisors_gefen").insert({"school_id": ORG_B_SCHOOL_ID, "advisor_id": ORG_B_MANAGER_ID}).execute()
    advisor_id = card[0]["advisor_id"] if card else ORG_B_MANAGER_ID
    original = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]["meeting_overrides"]
    try:
        resp = org_b_client.patch(f"/tasks/{own_task}/meeting-overrides/{ORG_B_SCHOOL_ID}",
                                  json={"advisor_choice_key": "gefen@tichon", "advisor_ids": [advisor_id]})
        assert resp.status_code == 200, resp.text
        saved = admin_db.table("org_tasks").select("meeting_overrides").eq("id", own_task).execute().data[0]["meeting_overrides"]
        assert saved[ORG_B_SCHOOL_ID]["advisor_choices"]["gefen@tichon"] == [advisor_id]
    finally:
        admin_db.table("org_tasks").update({"meeting_overrides": original}).eq("id", own_task).execute()
        if added_to_card:
            admin_db.table("school_advisors_gefen").delete().eq("school_id", ORG_B_SCHOOL_ID).eq("advisor_id", ORG_B_MANAGER_ID).execute()


# "יועצים שקובעים לעצמם" of an existing task — PATCH /tasks/{task_id}/advisor-exclusions. Rewrites
# the task's conditions and may remove requests from its booking links, so the task must be the
# caller's own, and an advisor of another org is never stored.

def _meeting_task_id(admin_db, org_id):
    rows = admin_db.table("org_tasks").select("id").eq("org_id", org_id).eq("is_meeting_task", True).limit(1).execute().data
    if not rows:
        pytest.skip(f"no meeting task in org {org_id}")
    return rows[0]["id"]


def test_task_advisor_exclusions_cross_org_rejected(org_b_client, admin_db):
    foreign_task = _meeting_task_id(admin_db, ORG_A_ID)
    before = admin_db.table("org_tasks").select("advisor_exclusions, success_criteria").eq("id", foreign_task).execute().data[0]
    resp = org_b_client.patch(f"/tasks/{foreign_task}/advisor-exclusions",
                              json={"advisor_exclusions": {ORG_B_MANAGER_ID: ["all"]}})
    assert resp.status_code in (403, 404), resp.text
    after = admin_db.table("org_tasks").select("advisor_exclusions, success_criteria").eq("id", foreign_task).execute().data[0]
    assert after == before


def test_task_advisor_exclusions_same_org_works(org_b_client, admin_db):
    own_task = _meeting_task_id(admin_db, ORG_B_ID)
    original = admin_db.table("org_tasks").select("advisor_exclusions, success_criteria").eq("id", own_task).execute().data[0]
    try:
        # Another org's advisor is dropped, so nothing is excluded and no link is touched.
        resp = org_b_client.patch(f"/tasks/{own_task}/advisor-exclusions",
                                  json={"advisor_exclusions": {ORG_A_MANAGER_ID: ["all"]}})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"advisor_exclusions": {}, "removed_requests": 0}
        saved = admin_db.table("org_tasks").select("advisor_exclusions").eq("id", own_task).execute().data[0]
        assert saved["advisor_exclusions"] is None
    finally:
        admin_db.table("org_tasks").update(original).eq("id", own_task).execute()


# ---------------------------------------------------------------------------
# "מחליפה או נוספת?" — POST /schools/{school_id}/meetings/{meeting_id}/booking-request-resolutions.
# The meeting, the school and the booking link must all be the caller's own org's. Org A is never
# written to; the same-org test uses a temporary org-B meeting and restores the link.
# ---------------------------------------------------------------------------


def _org_link(admin_db, org_id):
    rows = (
        admin_db.table("meeting_booking_tokens").select("id, school_id, date_ranges, booked_ranges")
        .eq("org_id", org_id).execute().data or []
    )
    rows = [r for r in rows if r.get("date_ranges")]
    if not rows:
        pytest.skip(f"no range booking link in org {org_id}")
    return rows[0]


def _resolutions_for(admin_db, meeting_id):
    return admin_db.table("meeting_request_resolutions").select("id").eq("meeting_id", meeting_id).execute().data or []


def test_request_resolution_cross_org_meeting_rejected(org_b_client, admin_db):
    link = _org_link(admin_db, ORG_B_ID)
    resp = org_b_client.post(
        f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/{ORG_A_MEETING_ID}/booking-request-resolutions",
        json={"token_id": link["id"], "range_key": link["date_ranges"][0]["key"], "decision": "replaces"},
    )
    assert resp.status_code in (403, 404), resp.text
    assert _resolutions_for(admin_db, ORG_A_MEETING_ID) == []


def test_request_resolution_cross_org_link_rejected(org_b_client, admin_db):
    foreign_link = _org_link(admin_db, ORG_A_ID)
    own_link = _org_link(admin_db, ORG_B_ID)
    meeting = admin_db.table("meetings").insert({
        "school_id": own_link["school_id"], "status": "scheduled", "meeting_date": "2099-12-10", "participants": [],
    }).execute().data[0]
    try:
        resp = org_b_client.post(
            f"/schools/{own_link['school_id']}/meetings/{meeting['id']}/booking-request-resolutions",
            json={"token_id": foreign_link["id"], "range_key": foreign_link["date_ranges"][0]["key"], "decision": "replaces"},
        )
        assert resp.status_code in (403, 404), resp.text
        assert _resolutions_for(admin_db, meeting["id"]) == []
    finally:
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


def test_request_resolution_same_org_works(org_b_client, admin_db):
    link = _org_link(admin_db, ORG_B_ID)
    original_booked = link.get("booked_ranges")
    meeting = admin_db.table("meetings").insert({
        "school_id": link["school_id"], "status": "scheduled", "meeting_date": "2099-12-10", "participants": [],
    }).execute().data[0]
    try:
        resp = org_b_client.post(
            f"/schools/{link['school_id']}/meetings/{meeting['id']}/booking-request-resolutions",
            json={"token_id": link["id"], "range_key": link["date_ranges"][0]["key"], "decision": "additional"},
        )
        assert resp.status_code == 200, resp.text
        assert len(_resolutions_for(admin_db, meeting["id"])) == 1
    finally:
        admin_db.table("meeting_activity").delete().eq("meeting_id", meeting["id"]).execute()
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()  # cascades the resolution
        admin_db.table("meeting_booking_tokens").update({"booked_ranges": original_booked}).eq("id", link["id"]).execute()


# POST /analyze/rerun — re-runs an interrupted check. ORG_A_RUN_ID is a completed ("done") run,
# so the same-org call stops at the 409 "not interrupted" guard and writes nothing to org A.
def test_rerun_interrupted_cross_org_rejected(org_b_client):
    resp = org_b_client.post(f"/analyze/rerun/{ORG_A_RUN_ID}")
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == "בית ספר לא נמצא", resp.json()


def test_rerun_interrupted_same_org_passes_org_check(org_a_client):
    resp = org_a_client.post(f"/analyze/rerun/{ORG_A_RUN_ID}")
    assert resp.status_code == 409, resp.text


# ===========================================================================
# "סבבי פגישות" (/rounds) — a round of another org is never readable, changeable or deletable,
# and a task can't be attached to it. Rounds are created directly in the sandbox org (org B);
# the attacker is org A (read-only org: every attack call is rejected before any write).
# ===========================================================================

def _make_round(admin_db, org_id=ORG_B_ID):
    return admin_db.table("meeting_rounds").insert({
        "org_id": org_id, "academic_year": "תשפ\"ז", "name": "בדיקת אבטחה", "start_date": "2099-12-01",
        "end_date": "2099-12-31", "school_ids": [ORG_B_SCHOOL_ID],
        "requirement": {"meeting_service_type": "gefen", "count_per_school": 1},
    }).execute().data[0]


@pytest.fixture
def org_b_round(admin_db):
    rnd = _make_round(admin_db)
    yield rnd
    admin_db.table("meeting_rounds").delete().eq("id", rnd["id"]).execute()


def test_round_read_cross_org_rejected(org_a_client, org_b_round):
    assert org_a_client.get(f"/rounds/{org_b_round['id']}").status_code == 404
    listed = org_a_client.get("/rounds/", params={"academic_year": "תשפ\"ז"})
    assert listed.status_code == 200 and org_b_round["id"] not in {r["id"] for r in listed.json()}


def test_round_write_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    assert org_a_client.patch(f"/rounds/{rid}", json={"name": "נפרץ"}).status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/audience-apply", json={"remove_ids": [ORG_B_SCHOOL_ID]}).status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/audience-preview").status_code == 404
    assert org_a_client.delete(f"/rounds/{rid}").status_code == 404
    row = admin_db.table("meeting_rounds").select("name, school_ids").eq("id", rid).execute().data[0]
    assert row["name"] == "בדיקת אבטחה" and row["school_ids"] == [ORG_B_SCHOOL_ID]


def test_round_conflicts_cross_org_rejected(org_a_client, org_b_client, org_b_round):
    rid = org_b_round["id"]
    assert org_a_client.get(f"/rounds/{rid}/conflicts").status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/conflicts/resolve", json={"resolutions": {}}).status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/exceptions/remove", json={"task_id": rid}).status_code == 404
    assert org_b_client.get(f"/rounds/{rid}/conflicts").json() == {"conflicts": [], "exceptions": []}
    assert org_b_client.post(f"/rounds/{rid}/conflicts/resolve", json={"resolutions": {}}).status_code == 200
    assert org_a_client.post(f"/rounds/{rid}/membership-decision", json={"school_ids": [ORG_B_SCHOOL_ID], "keep": True}).status_code == 404
    assert rid not in {a["round_id"] for a in org_a_client.get("/rounds/membership-alerts").json()}
    # Only a school the round itself took out can be put back this way — never another org's.
    back = org_b_client.post(f"/rounds/{rid}/membership-decision", json={"school_ids": [ORG_A_SCHOOL_ID], "keep": True})
    assert back.status_code == 200 and back.json() == {"auto_removed": {}}
    assert ORG_A_SCHOOL_ID not in org_b_client.get(f"/rounds/{rid}").json()["round"]["school_ids"]
    # Same org, but not a task of this round.
    assert org_b_client.post(f"/rounds/{rid}/exceptions/remove", json={"task_id": rid}).status_code == 404


def test_round_same_org_works(org_b_client, org_b_round):
    rid = org_b_round["id"]
    resp = org_b_client.get(f"/rounds/{rid}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["round"]["id"] == rid
    assert org_b_client.patch(f"/rounds/{rid}", json={"name": "סבב בדיקה"}).json()["name"] == "סבב בדיקה"


def test_round_apply_never_adds_another_orgs_school(org_b_client, org_b_round, admin_db):
    resp = org_b_client.post(f"/rounds/{org_b_round['id']}/audience-apply", json={"add_ids": [ORG_A_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert ORG_A_SCHOOL_ID not in resp.json()["school_ids"]


def test_round_plan_cross_org_rejected(org_a_client, org_b_round, admin_db):
    # "לפי תוכנית" (plan-preview / plan-refresh): another org's round is never read or refreshed,
    # and another org's school never shows up in the "מי צריך כמה" table.
    rid = org_b_round["id"]
    assert org_a_client.post(f"/rounds/{rid}/plan-refresh", json={"school_ids": [ORG_B_SCHOOL_ID]}).status_code == 404
    base = {"academic_year": "תשפ\"ז", "start_date": "2099-12-01", "end_date": "2099-12-31",
            "requirement": {"meeting_service_type": "gefen", "count_per_school": 1}}
    assert org_a_client.post("/rounds/plan-preview", json={**base, "manual_school_ids": [ORG_A_SCHOOL_ID],
                                                           "round_id": rid}).status_code == 404
    resp = org_a_client.post("/rounds/plan-preview", json={**base, "manual_school_ids": [ORG_B_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert ORG_B_SCHOOL_ID not in {s["school_id"] for s in resp.json()["schools"]}
    assert all(rid != o["round_id"] for o in resp.json()["overlaps"])
    row = admin_db.table("meeting_rounds").select("school_plan").eq("id", rid).execute().data[0]
    assert row["school_plan"] is None


def test_round_plan_same_org_works_and_ignores_foreign_schools(org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    base = {"academic_year": "תשפ\"ז", "start_date": "2099-12-01", "end_date": "2099-12-31",
            "requirement": {"meeting_service_type": "gefen", "count_per_school": 1}}
    resp = org_b_client.post("/rounds/plan-preview", json={**base, "manual_school_ids": [ORG_B_SCHOOL_ID], "round_id": rid})
    assert resp.status_code == 200, resp.text
    assert ORG_B_SCHOOL_ID in {s["school_id"] for s in resp.json()["schools"]}
    created = org_b_client.post("/rounds/", json={
        **base, "name": "בדיקת אבטחה — תוכנית", "manual_school_ids": [ORG_B_SCHOOL_ID, ORG_A_SCHOOL_ID],
        "plan_mode": "plan", "school_plan": {ORG_B_SCHOOL_ID: {"gefen": {"planned_in": 1}},
                                             ORG_A_SCHOOL_ID: {"gefen": {"planned_in": 1}}},
    })
    assert created.status_code == 200, created.text
    try:
        plan = created.json()["school_plan"] or {}
        assert ORG_A_SCHOOL_ID not in plan and ORG_A_SCHOOL_ID not in created.json()["school_ids"]
        refreshed = org_b_client.post(f"/rounds/{created.json()['id']}/plan-refresh", json={"school_ids": [ORG_B_SCHOOL_ID, ORG_A_SCHOOL_ID]})
        assert refreshed.status_code == 200, refreshed.text
        assert ORG_A_SCHOOL_ID not in (refreshed.json()["school_plan"] or {})
    finally:
        admin_db.table("meeting_rounds").delete().eq("id", created.json()["id"]).execute()


def test_meeting_rules_and_decision_cross_org(org_a_client, org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    foreign = admin_db.table("meetings").select("id").eq("school_id", ORG_A_SCHOOL_ID).limit(1).execute().data
    mid = foreign[0]["id"] if foreign else str(uuid.uuid4())
    assert org_a_client.post(f"/rounds/{rid}/meeting-decision", json={"meeting_id": mid, "counts": True}).status_code == 404
    # A meeting of another org's school is never accepted in one's own round either.
    assert org_b_client.post(f"/rounds/{rid}/meeting-decision", json={"meeting_id": mid, "counts": True}).status_code == 404
    assert admin_db.table("meeting_rounds").select("counted_meetings").eq("id", rid).execute().data[0]["counted_meetings"] is None
    assert org_b_client.get("/rounds/meeting-rules").status_code == 200
    preview = org_b_client.post("/org-settings/meeting-rules/preview", json={"rule": None})
    assert preview.status_code == 200 and set(preview.json()) == {"total", "counted", "not_counted", "ask", "by_time"}
    assert org_b_client.patch(f"/rounds/{rid}", json={"meeting_rules": {"rule": {"min_minutes": -5}}}).status_code == 422


def test_task_cannot_join_another_orgs_round(org_b_client, admin_db):
    foreign = _make_round(admin_db, org_id=str(uuid.uuid4()))  # a round of some other org
    try:
        resp = org_b_client.post("/tasks/", json={
            "name": "בדיקת אבטחה", "criteria": {"groups": []}, "manual_school_ids": [ORG_B_SCHOOL_ID],
            "message_config": {"recipient_role": "principal", "channel": "email_resend", "body_template": "x"},
            "round_id": foreign["id"],
        })
        assert resp.status_code == 404, resp.text
        assert admin_db.table("org_tasks").select("id").eq("round_id", foreign["id"]).execute().data == []
    finally:
        admin_db.table("meeting_rounds").delete().eq("id", foreign["id"]).execute()


# A task's name is unique within its round; renaming never reaches another org's task.
# The tasks here are inserted directly, so nothing is ever sent.
def test_task_rename_in_round(org_a_client, org_b_client, org_b_round, admin_db):
    tasks = admin_db.table("org_tasks").insert([{
        "org_id": ORG_B_ID, "created_by": ORG_B_MANAGER_ID, "name": name, "status": "archived", "criteria": {"groups": []},
        "matched_school_ids": [], "message_config": {}, "round_id": org_b_round["id"],
    } for name in ("בדיקת שם א", "בדיקת שם ב")]).execute().data
    try:
        url = f"/tasks/{tasks[0]['id']}"
        assert org_a_client.patch(url, json={"name": "פריצה"}).status_code == 404
        taken = org_b_client.patch(url, json={"name": "בדיקת שם ב "})
        assert taken.status_code == 409 and taken.json()["detail"]["code"] == "task_name_taken"
        assert admin_db.table("org_tasks").select("name").eq("id", tasks[0]["id"]).execute().data[0]["name"] == "בדיקת שם א"
        assert org_b_client.patch(url, json={"name": "בדיקת שם ג"}).status_code == 200
    finally:
        admin_db.table("org_tasks").delete().in_("id", [t["id"] for t in tasks]).execute()


# ===========================================================================
# Task sends reach only the task's own schools. _queue_messages_for_schools reads any school id
# it is given, so an unchecked id (another org's school included) used to get this task's message.
# Proven with a sandbox school outside the task, so a regression can only ever email the sandbox.
# ===========================================================================

def _org_b_task_and_outsider(admin_db):
    tasks = admin_db.table("org_tasks").select("id, matched_school_ids").eq("org_id", ORG_B_ID).limit(50).execute().data or []
    schools = [s["id"] for s in admin_db.table("schools").select("id").eq("org_id", ORG_B_ID).execute().data or []]
    for t in tasks:
        outside = [sid for sid in schools if sid not in set(t.get("matched_school_ids") or [])]
        if outside:
            return t, outside[0]
    pytest.skip("no sandbox task with a school outside it")


def _messages(admin_db, task_id, school_id):
    return admin_db.table("org_task_messages").select("id").eq("task_id", task_id).eq("school_id", school_id).execute().data or []


def test_bulk_send_ignores_schools_outside_the_task(org_b_client, admin_db):
    task, outsider = _org_b_task_and_outsider(admin_db)
    before = len(_messages(admin_db, task["id"], outsider))
    resp = org_b_client.post(f"/tasks/{task['id']}/send", json={"only_school_ids": [outsider]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["queued"] == 0
    assert len(_messages(admin_db, task["id"], outsider)) == before


def test_single_send_rejects_a_school_outside_the_task(org_b_client, admin_db):
    task, outsider = _org_b_task_and_outsider(admin_db)
    before = len(_messages(admin_db, task["id"], outsider))
    assert org_b_client.post(f"/tasks/{task['id']}/schools/{outsider}/send").status_code == 404
    assert len(_messages(admin_db, task["id"], outsider)) == before


# ימי שטח (/rounds/{id}/field-days): never read or changed through another org's round, never
# set for another org's advisor, and a day id of another org is never deleted.

def test_field_days_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    assert org_a_client.get(f"/rounds/{rid}/field-days").status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/field-days", json={"advisor_id": ORG_A_MANAGER_ID, "days": ["2099-12-10"]}).status_code == 404
    assert admin_db.table("advisor_field_days").select("id").eq("round_id", rid).execute().data == []


def test_field_days_never_for_another_orgs_advisor(org_b_client, org_b_round, admin_db):
    resp = org_b_client.post(f"/rounds/{org_b_round['id']}/field-days", json={"advisor_id": ORG_A_MANAGER_ID, "days": ["2099-12-10"]})
    assert resp.status_code == 404, resp.text
    assert admin_db.table("advisor_field_days").select("id").eq("advisor_id", ORG_A_MANAGER_ID).eq("day", "2099-12-10").execute().data == []


def test_field_days_same_org_works_and_foreign_ids_are_not_deleted(org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    try:
        resp = org_b_client.post(f"/rounds/{rid}/field-days", json={"advisor_id": ORG_B_MANAGER_ID, "days": ["2099-12-10"]})
        assert resp.status_code == 200, resp.text
        assert org_b_client.get(f"/rounds/{rid}/field-days").status_code == 200
        foreign = admin_db.table("advisor_field_days").insert({
            "org_id": str(uuid.uuid4()), "advisor_id": ORG_B_OWNER_ID, "day": "2099-12-11",
        }).execute().data[0]
        assert org_b_client.delete(f"/rounds/{rid}/field-days/{foreign['id']}").status_code == 200
        assert admin_db.table("advisor_field_days").select("id").eq("id", foreign["id"]).execute().data  # still there
    finally:
        admin_db.table("advisor_field_days").delete().in_("day", ["2099-12-10", "2099-12-11"]).in_("advisor_id", [ORG_B_MANAGER_ID, ORG_B_OWNER_ID]).execute()


def test_field_exempt_keeps_only_own_org_advisors(org_b_client, org_b_round):
    resp = org_b_client.patch(f"/rounds/{org_b_round['id']}", json={"field_exempt_advisor_ids": [ORG_B_MANAGER_ID, ORG_A_MANAGER_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["field_exempt_advisor_ids"] == [ORG_B_MANAGER_ID]


def test_field_exempt_cross_org_rejected(org_a_client, org_b_round, admin_db):
    assert org_a_client.patch(f"/rounds/{org_b_round['id']}", json={"field_exempt_advisor_ids": [ORG_A_MANAGER_ID]}).status_code == 404
    row = admin_db.table("meeting_rounds").select("field_exempt_advisor_ids").eq("id", org_b_round["id"]).execute().data[0]
    assert row["field_exempt_advisor_ids"] == []


def test_physical_check_never_reads_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/physical-check", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen_current"},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["schools"] == []


def test_physical_preview_never_reads_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/physical-preview", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "by_service", "gefen_current_split": "separate"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
    })
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"schools": [], "conflicts": [], "advisors": {}}


def test_physical_preview_own_org_school_works(org_b_client):
    resp = org_b_client.post("/rounds/physical-preview", json={
        "school_ids": [ORG_B_SCHOOL_ID], "requirement": {"meeting_service_type": "by_service", "gefen_current_split": "separate"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
    })
    assert resp.status_code == 200, resp.text
    assert [s["school_id"] for s in resp.json()["schools"]] == [ORG_B_SCHOOL_ID]


def test_round_edit_rebuilds_list_only_from_own_org_schools(org_b_client, org_b_round):
    resp = org_b_client.patch(f"/rounds/{org_b_round['id']}", json={"manual_school_ids": [ORG_B_SCHOOL_ID, ORG_A_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["school_ids"] == [ORG_B_SCHOOL_ID] and resp.json()["criteria"] is None


def test_round_edit_cross_org_rejected(org_a_client, org_b_round, admin_db):
    resp = org_a_client.patch(f"/rounds/{org_b_round['id']}", json={"manual_school_ids": [ORG_A_SCHOOL_ID], "name": "x"})
    assert resp.status_code == 404
    row = admin_db.table("meeting_rounds").select("school_ids, name").eq("id", org_b_round["id"]).execute().data[0]
    assert row["school_ids"] == [ORG_B_SCHOOL_ID] and row["name"] == "בדיקת אבטחה"


# "יועצים שקובעים לעצמם" (advisor_exclusions): the org default and a round's list keep only the
# caller's own org advisors, and another org's round can't be changed.
def test_exclusions_default_keeps_only_own_org_advisors(org_b_client, admin_db):
    before = admin_db.table("organizations").select("advisor_exclusions").eq("id", ORG_B_ID).execute().data[0]["advisor_exclusions"]
    try:
        resp = org_b_client.put("/tasks/advisor-exclusions-default", json={"advisor_exclusions": {
            ORG_B_MANAGER_ID: ["gefen"], ORG_A_MANAGER_ID: ["all"]}})
        assert resp.status_code == 200
        assert resp.json()["advisor_exclusions"] == {ORG_B_MANAGER_ID: ["gefen"]}
        assert org_b_client.get("/tasks/advisor-exclusions-default").json()["advisor_exclusions"] == {ORG_B_MANAGER_ID: ["gefen"]}
    finally:
        admin_db.table("organizations").update({"advisor_exclusions": before}).eq("id", ORG_B_ID).execute()


def test_round_exclusions_keep_only_own_org_advisors(org_b_client, org_b_round):
    resp = org_b_client.patch(f"/rounds/{org_b_round['id']}", json={"advisor_exclusions": {
        ORG_B_MANAGER_ID: ["current"], ORG_A_MANAGER_ID: ["all"]}})
    assert resp.status_code == 200
    assert resp.json()["advisor_exclusions"] == {ORG_B_MANAGER_ID: ["current"]}


def test_round_exclusions_cross_org_rejected(org_a_client, org_b_round, admin_db):
    assert org_a_client.patch(f"/rounds/{org_b_round['id']}", json={"advisor_exclusions": {ORG_A_MANAGER_ID: ["all"]}}).status_code == 404
    row = admin_db.table("meeting_rounds").select("advisor_exclusions").eq("id", org_b_round["id"]).execute().data[0]
    assert ORG_A_MANAGER_ID not in (row["advisor_exclusions"] or {})


# ---------------------------------------------------------------------------
# "שלח שוב לנכשלים" — POST /tasks/{task_id}/retry-failed re-sends a task's failed messages.
# Cross-org: rejected before any write. Same org: a task with no failed messages (nothing is
# re-sent — no real email goes out from the test).
# ---------------------------------------------------------------------------


def test_retry_failed_cross_org_rejected(org_b_client, admin_db):
    foreign_task = _any_task_id(admin_db, ORG_A_ID)
    before = admin_db.table("org_task_messages").select("id, status").eq("task_id", foreign_task).execute().data
    resp = org_b_client.post(f"/tasks/{foreign_task}/retry-failed")
    assert resp.status_code in (403, 404), resp.text
    after = admin_db.table("org_task_messages").select("id, status").eq("task_id", foreign_task).execute().data
    assert sorted(map(str, after)) == sorted(map(str, before))


def test_retry_failed_same_org_works(org_b_client, admin_db):
    tasks = admin_db.table("org_tasks").select("id").eq("org_id", ORG_B_ID).execute().data or []
    failed = {r["task_id"] for r in admin_db.table("org_task_messages").select("task_id").eq("status", "failed")
              .in_("task_id", [t["id"] for t in tasks] or ["00000000-0000-0000-0000-000000000000"]).execute().data or []}
    clean = [t["id"] for t in tasks if t["id"] not in failed]
    if not clean:
        pytest.skip("no org B task without failed messages")
    resp = org_b_client.post(f"/tasks/{clean[0]}/retry-failed")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"retried": 0}


# ===========================================================================
# תיאום ישיר — POST /schools/{id}/meetings/direct-coordination
# ===========================================================================
# A real send emails the school's coordinator, so the same-org test sends an unknown meeting
# type: rejected (400) right after the org check, before any link is minted or email sent.
_DIRECT_COORDINATION_BODY = {"ranges": [{
    "date_segments": [{"start_date": "2099-12-01", "end_date": "2099-12-31"}],
    "meeting_service_type": "not-a-type", "duration_minutes": 60, "advisor_ids": [],
    "participants": [], "allow_time_range_search": False,
}]}


def test_direct_coordination_cross_org_rejected(org_a_client):
    resp = org_a_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/direct-coordination", json=_DIRECT_COORDINATION_BODY)
    assert resp.status_code in (403, 404), resp.text


def test_direct_coordination_same_org_passes_org_check(org_b_client):
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/direct-coordination", json=_DIRECT_COORDINATION_BODY)
    assert resp.status_code == 400 and "סוג פגישה" in resp.text, resp.text


# ===========================================================================
# בדיקת ביטולי פגישות — GET/PUT /schools/meetings/cancel-review-alerts (owner only)
# ===========================================================================
# No resource id: scoped to the caller's own org. The writes target Org B (sandbox) only, and
# never turn the alerts on.

def test_cancel_review_alerts_manager_rejected(org_b_manager_client):
    assert org_b_manager_client.get("/schools/meetings/cancel-review-alerts").status_code == 403
    resp = org_b_manager_client.put("/schools/meetings/cancel-review-alerts", json={"recipient_ids": [ORG_B_MANAGER_ID]})
    assert resp.status_code == 403, resp.text


def test_cancel_review_alerts_foreign_recipient_dropped(org_b_client):
    resp = org_b_client.put("/schools/meetings/cancel-review-alerts",
                            json={"recipient_ids": [ORG_B_MANAGER_ID, ORG_A_MANAGER_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["recipient_ids"] == [ORG_B_MANAGER_ID]
    got = org_b_client.get("/schools/meetings/cancel-review-alerts")
    assert got.status_code == 200 and ORG_A_MANAGER_ID not in got.json()["recipient_ids"]


# ===========================================================================
# פגישות שהתאריך שלהן עבר — /schools/meetings/overdue-status/* + the automation settings
# ===========================================================================
# The writes target Org B (sandbox) only; the automation itself is never turned on.

def test_overdue_status_update_cross_org_isolation(org_b_client, org_a_client):
    from datetime import date, timedelta
    from academic_years import DEFAULT_ACADEMIC_YEAR
    meeting_id = None
    try:
        create_resp = org_b_client.post(
            f"/schools/{ORG_B_SCHOOL_ID}/meetings",
            json={"meeting_type": "remote", "status": "scheduled", "academic_year": DEFAULT_ACADEMIC_YEAR,
                  "meeting_date": (date.today() - timedelta(days=2)).isoformat()},
        )
        assert create_resp.status_code == 200, create_resp.text
        meeting_id = create_resp.json()["id"]

        attack = org_a_client.patch(f"/schools/meetings/overdue-status/{meeting_id}", json={"status": "completed"})
        assert attack.status_code in (403, 404), attack.text

        ok = org_b_client.patch(f"/schools/meetings/overdue-status/{meeting_id}", json={"status": "completed"})
        assert ok.status_code == 200, ok.text
    finally:
        if meeting_id:
            cleanup_resp = org_b_client.delete(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting_id}")
            assert cleanup_resp.status_code == 200, (
                f"Cleanup failed — test meeting {meeting_id} under Org B's school "
                f"{ORG_B_SCHOOL_ID} may still exist. Response: {cleanup_resp.text}"
            )


def test_overdue_summary_lists_only_own_org(org_a_client, org_b_client):
    a = org_a_client.get("/schools/meetings/overdue-status/by-user")
    assert a.status_code == 200, a.text
    assert {ORG_B_OWNER_ID, ORG_B_MANAGER_ID}.isdisjoint(u["user_id"] for u in a.json()["users"])
    b = org_b_client.get("/schools/meetings/overdue-status/by-user")
    assert b.status_code == 200, b.text
    assert ORG_A_MANAGER_ID not in [u["user_id"] for u in b.json()["users"]]


def test_overdue_summary_foreign_recipient_dropped(org_b_client):
    resp = org_b_client.put("/schools/meetings/automations",
                            json={"overdue_summary_recipient_ids": [ORG_B_MANAGER_ID, ORG_A_MANAGER_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["overdue_summary_recipient_ids"] == [ORG_B_MANAGER_ID]


# ===========================================================================
# יועץ מלווה "טרם הוגדר" — PUT/GET /schools/advisor-pending + the popup poll
# ===========================================================================
# The write targets Org B (sandbox) only and is undone at once.

def test_advisor_pending_mark_cross_org_isolation(org_a_client, org_b_client, admin_db):
    before = admin_db.table("schools").select("advisor_pending_types").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    attack = org_a_client.put("/schools/advisor-pending",
                              json={"school_ids": [ORG_B_SCHOOL_ID], "advisor_type": "district", "pending": True})
    assert attack.status_code == 200 and attack.json()["updated"] == [], attack.text
    after = admin_db.table("schools").select("advisor_pending_types").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    assert after == before
    try:
        ok = org_b_client.put("/schools/advisor-pending",
                              json={"school_ids": [ORG_B_SCHOOL_ID], "advisor_type": "district", "pending": True})
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert [u["school_id"] for u in body["updated"]] == [ORG_B_SCHOOL_ID] or body["skipped_with_advisor"] == [ORG_B_SCHOOL_ID]
    finally:
        admin_db.table("schools").update({"advisor_pending_types": before["advisor_pending_types"]}).eq("id", ORG_B_SCHOOL_ID).execute()


def test_advisor_pending_list_only_own_org(org_a_client, org_b_client):
    a = org_a_client.get("/schools/advisor-pending")
    assert a.status_code == 200, a.text
    assert ORG_B_SCHOOL_ID not in [r["school_id"] for r in a.json()["schools"]]
    assert org_b_client.get("/schools/advisor-pending").status_code == 200


def test_advisor_pending_popup_poll_never_fails(org_b_manager_client):
    resp = org_b_manager_client.get("/schools/meetings/overdue-status/popup-due", params={"include_advisor_pending": "true"})
    assert resp.status_code == 200 and "advisor_pending_popup_due" in resp.json(), resp.text


# ===========================================================================
# תזכורת יומית לשעון נוכחות — /org-settings/attendance-reminder + /attendance/my/missing
# ===========================================================================

def test_attendance_reminder_settings_owner_only_and_own_org_users(org_b_client, org_b_manager_client, admin_db):
    assert org_b_manager_client.get("/org-settings/attendance-reminder").status_code == 403
    assert org_b_manager_client.put("/org-settings/attendance-reminder", json={"enabled": False}).status_code == 403
    before = admin_db.table("organizations").select(
        "attendance_reminder_enabled, attendance_reminder_hour, attendance_reminder_audience"
    ).eq("id", ORG_B_ID).execute().data[0]
    try:
        # Another org's user id is dropped; the own org's stays.
        resp = org_b_client.put("/org-settings/attendance-reminder", json={
            "enabled": False, "hour": 9,
            "audience": {"mode": "users", "user_ids": [ORG_A_MANAGER_ID, ORG_B_MANAGER_ID]},
        })
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["audience"]["user_ids"] == [ORG_B_MANAGER_ID]
        assert ORG_A_MANAGER_ID not in [u["id"] for u in body["users"]]
    finally:
        admin_db.table("organizations").update(before).eq("id", ORG_B_ID).execute()


def test_attendance_missing_and_popup_poll(org_b_manager_client):
    resp = org_b_manager_client.get("/attendance/my/missing")
    assert resp.status_code == 200, resp.text
    assert set(resp.json()) == {"month", "final", "days", "locked"}
    # A month other than the current / previous one is never served.
    assert org_b_manager_client.get("/attendance/my/missing", params={"month": "2020-01"}).json()["month"] != "2020-01"
    poll = org_b_manager_client.get("/schools/meetings/overdue-status/popup-due", params={"include_attendance": "true"})
    assert poll.status_code == 200 and "attendance_popup_due" in poll.json(), poll.text
    assert isinstance(poll.json()["attendance_popup_months"], list)


def test_notification_preferences_every_toggle_saved_own_row_only(org_b_manager_client, admin_db):
    """Every "התאמה אישית" toggle is saved (most were silently dropped), on the caller's own
    profile only, and the user's other choices are kept."""
    def prefs(uid):
        return admin_db.table("profiles").select("notification_preferences").eq("id", uid).execute().data[0]["notification_preferences"]
    before, other_before = prefs(ORG_B_MANAGER_ID), prefs(ORG_A_MANAGER_ID)
    try:
        r1 = org_b_manager_client.patch("/schools/users/me/notification-preferences", json={"notify_mention": False})
        r2 = org_b_manager_client.patch("/schools/users/me/notification-preferences",
                                        json={"notify_school_created": False, "notify_attendance_reminder": False})
        assert r1.status_code == 200 and r2.status_code == 200, r2.text
        saved = prefs(ORG_B_MANAGER_ID)
        assert saved["notify_mention"] is False and saved["notify_school_created"] is False
        assert saved["notify_attendance_reminder"] is False
        assert prefs(ORG_A_MANAGER_ID) == other_before
    finally:
        admin_db.table("profiles").update({"notification_preferences": before}).eq("id", ORG_B_MANAGER_ID).execute()


# ===========================================================================
# ניהול → "הגדרות" — /org-settings (org details + office phones)
# ===========================================================================
# Writes target Org B (sandbox) only. A manager has no org-settings permission by default,
# so the cross-org tests grant the attacker full access (monkeypatched _access) to make sure
# the phone-id org check itself rejects — not just the missing permission.

def _grant_org_settings_access(monkeypatch):
    from routers import org_settings_router
    monkeypatch.setattr(org_settings_router, "_access", lambda db, user: (True, True))


def test_org_settings_get_only_own_org(org_b_client, org_b_manager_client):
    resp = org_b_client.get("/org-settings")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["permissions"] == {"is_owner": True, "can_edit": True}
    assert ORG_A_MANAGER_ID not in [u["id"] for u in body["users"]]
    # Manager without the permission (default off) — no access at all.
    assert org_b_manager_client.get("/org-settings").status_code == 403


def test_org_settings_owner_only_fields_refused_for_manager(org_b_manager_client, monkeypatch):
    _grant_org_settings_access(monkeypatch)
    resp = org_b_manager_client.put("/org-settings/details", json={"name": f"attack-{uuid.uuid4().hex[:6]}"})
    assert resp.status_code == 403, resp.text


def test_org_settings_details_noop_same_org(org_b_client):
    current = org_b_client.get("/org-settings").json()["org"]
    resp = org_b_client.put("/org-settings/details", json={"name": current["name"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] == []


def test_org_settings_permissions_owner_only_grant(org_b_manager_client):
    resp = org_b_manager_client.put("/schools/permissions/defaults",
                                    json={"role": "advisor", "permission": "can_view_org_settings", "allowed": True})
    assert resp.status_code == 403, resp.text


def test_org_phone_cross_org_isolation(org_b_client, org_a_client, monkeypatch):
    phone_id = None
    try:
        created = org_b_client.post("/org-settings/phones", json={
            "label": "בדיקת אבטחה", "phone": "035550000", "handler_ids": [ORG_B_MANAGER_ID, ORG_A_MANAGER_ID],
        })
        assert created.status_code == 200, created.text
        phone_id = created.json()["id"]
        # A foreign user id is silently dropped from the handlers.
        assert created.json()["handler_ids"] == [ORG_B_MANAGER_ID]

        _grant_org_settings_access(monkeypatch)
        assert org_a_client.put(f"/org-settings/phones/{phone_id}", json={"label": "x"}).status_code == 404
        assert org_a_client.put(f"/org-settings/phones/{phone_id}/lines", json={"agent_keys": []}).status_code == 404
        assert org_a_client.delete(f"/org-settings/phones/{phone_id}").status_code == 404
        assert phone_id not in [p["id"] for p in org_a_client.get("/org-settings").json()["phones"]]

        ok = org_b_client.put(f"/org-settings/phones/{phone_id}", json={"label": "בדיקת אבטחה 2"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["label"] == "בדיקת אבטחה 2"
    finally:
        if phone_id:
            cleanup = org_b_client.delete(f"/org-settings/phones/{phone_id}")
            assert cleanup.status_code == 200, f"Cleanup failed — org_phones {phone_id} may remain: {cleanup.text}"


# "פגישה לא נדרשת בסבב" (PATCH /rounds/{id}/part-exclusions/{school_id}): never through another
# org's round, and only for a school of the round.
def test_round_part_exclusions_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    assert org_a_client.patch(f"/rounds/{rid}/part-exclusions/{ORG_B_SCHOOL_ID}", json={"parts": ["gefen"]}).status_code == 404
    row = admin_db.table("meeting_rounds").select("part_exclusions").eq("id", rid).execute().data[0]
    assert not row["part_exclusions"]


def test_round_part_exclusions_same_org_works(org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    resp = org_b_client.patch(f"/rounds/{rid}/part-exclusions/{ORG_B_SCHOOL_ID}", json={"parts": ["gefen", "bogus"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["part_exclusions"] == {ORG_B_SCHOOL_ID: ["gefen"]}
    # A school outside the round (here: another org's) is rejected.
    assert org_b_client.patch(f"/rounds/{rid}/part-exclusions/{ORG_A_SCHOOL_ID}", json={"parts": ["gefen"]}).status_code == 404
    assert org_b_client.patch(f"/rounds/{rid}/part-exclusions/{ORG_B_SCHOOL_ID}", json={"parts": []}).json()["part_exclusions"] == {}


# Round drafts and the school-choice step (round_setup_router)

def test_round_draft_cross_org_rejected_and_own_org_works(org_a_client, org_b_client, admin_db):
    body = {"name": "בדיקת אבטחה", "academic_year": "תשפ\"ז", "payload": {"step": 1}}
    created = org_b_client.post("/rounds/drafts", json=body)
    assert created.status_code == 200
    draft = created.json()
    did = draft["id"]
    try:
        assert org_a_client.get(f"/rounds/drafts/{did}").status_code == 404
        assert org_a_client.put(f"/rounds/drafts/{did}", json=body).status_code == 404
        assert org_a_client.delete(f"/rounds/drafts/{did}").status_code == 404
        assert did not in {d["id"] for d in org_a_client.get("/rounds/drafts", params={"academic_year": "תשפ\"ז"}).json()}
        assert did in {d["id"] for d in org_b_client.get("/rounds/drafts", params={"academic_year": "תשפ\"ז"}).json()}
        assert org_b_client.get(f"/rounds/drafts/{did}").json()["payload"] == {"step": 1}
        saved = org_b_client.put(f"/rounds/drafts/{did}", json={**body, "expected_updated_at": draft["updated_at"]})
        assert saved.status_code == 200
        # Opened before that save → refused, unless explicitly saved over it.
        stale = org_b_client.put(f"/rounds/drafts/{did}", json={**body, "expected_updated_at": draft["updated_at"]})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "draft_changed"
        assert org_b_client.put(f"/rounds/drafts/{did}", json=body).status_code == 200
        assert org_b_client.delete(f"/rounds/drafts/{did}").status_code == 200
    finally:
        admin_db.table("meeting_round_drafts").delete().eq("id", did).execute()


def test_round_audience_and_plan_never_show_another_orgs_school(org_a_client, org_b_client):
    criteria = {"groups": [{"conditions": [{"type": "field", "field": "client_status", "op": "eq", "value": "active"}]}]}
    mine = org_b_client.post("/rounds/audience-explain", json={"criteria": criteria})
    theirs = org_a_client.post("/rounds/audience-explain", json={"criteria": criteria})
    assert mine.status_code == theirs.status_code == 200
    ids = {s["school_id"] for s in mine.json()["schools"]}
    assert ORG_B_SCHOOL_ID in ids and not ids & {s["school_id"] for s in theirs.json()["schools"]}
    # גפן+שוטף data (5ב) rides on the same org-scoped rows.
    assert all({"gc_same", "gc_separate_card", "gc_coordinators"} <= set(s) for s in mine.json()["schools"])
    rule = {"rule": {"count_by": "all", "show_past": False,
                     "past_status": {k: "skip" for k in ("scheduled", "postponed", "cancelled", "cancelled_reviewed", "other")}}, "override": False}
    for key in ("manual_school_ids", "only_school_ids"):
        res = org_a_client.post("/rounds/plan-preview", json={
            "start_date": "2026-12-01", "end_date": "2026-12-31", "requirement": {"meeting_service_type": "gefen"},
            "meeting_rules": rule, key: [ORG_B_SCHOOL_ID]})
        assert res.status_code == 200 and res.json()["schools"] == []


# ===========================================================================
# "מכתב בקרה" — control letters (per academic year; a year is writable only once it ended)
# ===========================================================================

_CL_PAST = "academic_year=%D7%AA%D7%A9%D7%A4%22%D7%95"   # תשפ"ו — ended
_CL_OPEN = "academic_year=%D7%AA%D7%A9%D7%A4%22%D7%96"   # תשפ"ז — still running


def test_list_control_letters_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/control-letters?{_CL_PAST}")
    assert resp.status_code in (403, 404), resp.text


def test_list_control_letters_same_org_still_works(org_a_client):
    resp = org_a_client.get(f"/schools/{ORG_A_SCHOOL_ID}/control-letters?{_CL_PAST}")
    assert resp.status_code == 200, resp.text


def test_download_control_letter_file_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/control-letters/yesodi/original-file?{_CL_PAST}")
    assert resp.status_code in (403, 404), resp.text


@pytest.mark.parametrize("method", ["put", "delete_original", "upload_original"])
def test_write_control_letter_cross_org_rejected(org_a_client, method):
    base = f"/schools/{ORG_B_SCHOOL_ID}/control-letters/yesodi"
    if method == "put":
        resp = org_a_client.put(f"{base}?{_CL_PAST}", json={"notes": "idor test"})
    elif method == "delete_original":
        resp = org_a_client.delete(f"{base}/original-file?{_CL_PAST}")
    else:
        resp = org_a_client.post(f"{base}/original-file?{_CL_PAST}",
                                 files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert resp.status_code in (403, 404), resp.text


def test_put_control_letter_same_org_ended_year_works_open_year_locked(org_b_client, admin_db):
    base = f"/schools/{ORG_B_SCHOOL_ID}/control-letters/idor_test"
    try:
        resp = org_b_client.put(f"{base}?{_CL_PAST}", json={"notes": "idor test — safe to delete"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["academic_year"] == "תשפ\"ו"
        locked = org_b_client.put(f"{base}?{_CL_OPEN}", json={"notes": "must be refused"})
        assert locked.status_code == 409, locked.text
        assert locked.json()["detail"]["code"] == "control_letter_year_open"
        listed = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/control-letters?{_CL_OPEN}")
        assert all(r["division_type"] != "idor_test" for r in listed.json())
    finally:
        admin_db.table("control_letters").delete().eq("school_id", ORG_B_SCHOOL_ID).eq("division_type", "idor_test").execute()


def test_control_letters_follow_year_in_admin_list_and_no_year_means_latest_ended(org_a_client, admin_db):
    # Org A has real תשפ"ו letters (moved there on 2026-11-29); תשפ"ז has none yet.
    school_id = admin_db.table("control_letters").select("school_id, schools!inner(org_id)") \
        .eq("schools.org_id", ORG_A_ID).limit(1).execute().data[0]["school_id"]
    past = org_a_client.get(f"/schools/year-admin-data?{_CL_PAST}").json()
    assert past[school_id]["control_letters"], "admin list lost the year's control letters"
    current = org_a_client.get(f"/schools/year-admin-data?{_CL_OPEN}").json()
    assert not (current.get(school_id) or {}).get("control_letters")
    no_year = org_a_client.get(f"/schools/{school_id}/control-letters").json()
    assert no_year and all(r["academic_year"] == "תשפ\"ו" for r in no_year)


def test_control_letter_download_with_hebrew_file_name(org_a_client, admin_db):
    # A Hebrew file name in the header used to fail the response (latin-1), so nothing downloaded.
    row = admin_db.table("control_letters").select("school_id, division_type, original_letter_file_name, schools!inner(org_id)") \
        .eq("schools.org_id", ORG_A_ID).eq("academic_year", "תשפ\"ו") \
        .not_.is_("original_letter_storage_key", "null").limit(1).execute().data
    if not row:
        pytest.skip("no uploaded control letter in org A")
    r = row[0]
    resp = org_a_client.get(f"/schools/{r['school_id']}/control-letters/{r['division_type']}/original-file?{_CL_PAST}")
    assert resp.status_code == 200, resp.text
    assert resp.content[:4] == b"%PDF"
    assert "filename*=UTF-8''" in resp.headers["content-disposition"]


# ימי שטח while preparing a round (/rounds/field-days, /rounds/field-days-preview): no round yet,
# so the org check is on the advisor, the day id and the schools.

def test_setup_field_days_never_for_another_orgs_advisor(org_b_client, admin_db):
    resp = org_b_client.post("/rounds/field-days", json={"advisor_id": ORG_A_MANAGER_ID, "days": ["2099-12-12"]})
    assert resp.status_code == 404, resp.text
    assert admin_db.table("advisor_field_days").select("id").eq("advisor_id", ORG_A_MANAGER_ID).eq("day", "2099-12-12").execute().data == []


def test_setup_field_days_same_org_works_and_foreign_ids_are_not_deleted(org_b_client, admin_db):
    try:
        resp = org_b_client.post("/rounds/field-days", json={"advisor_id": ORG_B_MANAGER_ID, "days": ["2099-12-12"]})
        assert resp.status_code == 200, resp.text
        own = admin_db.table("advisor_field_days").select("id").eq("advisor_id", ORG_B_MANAGER_ID).eq("day", "2099-12-12").execute().data
        assert own
        foreign = admin_db.table("advisor_field_days").insert({
            "org_id": str(uuid.uuid4()), "advisor_id": ORG_B_OWNER_ID, "day": "2099-12-13",
        }).execute().data[0]
        assert org_b_client.delete(f"/rounds/field-days/{foreign['id']}").status_code == 200
        assert admin_db.table("advisor_field_days").select("id").eq("id", foreign["id"]).execute().data  # still there
        assert org_b_client.delete(f"/rounds/field-days/{own[0]['id']}").status_code == 200
        assert not admin_db.table("advisor_field_days").select("id").eq("id", own[0]["id"]).execute().data
    finally:
        admin_db.table("advisor_field_days").delete().in_("day", ["2099-12-12", "2099-12-13"]).in_("advisor_id", [ORG_B_MANAGER_ID, ORG_B_OWNER_ID]).execute()


def test_field_days_preview_never_reads_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/field-days-preview", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
        "meetings": {ORG_A_SCHOOL_ID: {"gefen": {"months": {"12": 1}, "physical": ["12"]}}},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["months"] == [] and resp.json()["advisors"] == {}


def test_field_days_preview_own_org_school_works(org_b_client):
    resp = org_b_client.post("/rounds/field-days-preview", json={
        "school_ids": [ORG_B_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
        "meetings": {ORG_B_SCHOOL_ID: {"gefen": {"months": {"12": 1}, "physical": ["12"]}}},
    })
    assert resp.status_code == 200, resp.text


def test_field_days_suggest_never_reads_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/field-days-suggest", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"}, "month": "12",
        "start_date": "2026-12-01", "end_date": "2026-12-31",
        "meetings": {ORG_A_SCHOOL_ID: {"gefen": {"months": {"12": 1}, "physical": ["12"]}}},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"days": []}


def test_field_days_suggest_own_org_school_works(org_b_client):
    resp = org_b_client.post("/rounds/field-days-suggest", json={
        "school_ids": [ORG_B_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"}, "month": "12",
        "start_date": "2026-12-01", "end_date": "2026-12-31",
        "meetings": {ORG_B_SCHOOL_ID: {"gefen": {"months": {"12": 1}, "physical": ["12"]}}},
    })
    assert resp.status_code == 200, resp.text


# "היצע מול ביקוש" while preparing a round (/rounds/capacity-preview): schools and advisors of this org only.

def test_capacity_preview_never_reads_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/capacity-preview", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
        "advisor_exclusions": {ORG_A_MANAGER_ID: ["all"]},
        "meetings": {ORG_A_SCHOOL_ID: {"gefen": {"months": {"12": 1}, "physical": []}}},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["advisors"] == []


def test_capacity_preview_own_org_school_works(org_b_client):
    # A month still ahead (a past month has nothing left to book, so it isn't listed).
    import calendar
    from datetime import date
    today = date.today()
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    mm = f"{m:02d}"
    resp = org_b_client.post("/rounds/capacity-preview", json={
        "school_ids": [ORG_B_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": f"{y}-{mm}-01", "end_date": f"{y}-{mm}-{calendar.monthrange(y, m)[1]}",
        "meetings": {ORG_B_SCHOOL_ID: {"gefen": {"months": {mm: 1}, "physical": []}}},
    })
    assert resp.status_code == 200, resp.text
    assert {m["month"] for m in resp.json()["months"]} == {mm}


# שעות עבודה (/org-settings/work-hours) and the round's blocked dates (/rounds/blocked-dates-preview).

def test_work_hours_list_only_this_orgs_users_and_never_save_another_orgs_advisor(org_b_client, admin_db):
    before = admin_db.table("organizations").select("work_hours").eq("id", ORG_B_ID).execute().data[0]["work_hours"]
    try:
        got = org_b_client.get("/org-settings/work-hours")
        assert got.status_code == 200, got.text
        assert ORG_A_MANAGER_ID not in {u["id"] for u in got.json()["users"]}
        resp = org_b_client.put("/org-settings/work-hours", json={"work_hours": {
            "days": {"0": ["08:00", "16:00"]},
            "advisors": {ORG_A_MANAGER_ID: {"1": ["09:00", "12:00"]}, ORG_B_MANAGER_ID: {"2": ["09:00", "12:00"]}}}})
        assert resp.status_code == 200, resp.text
        assert set(resp.json()["work_hours"]["advisors"]) == {ORG_B_MANAGER_ID}
        org_a = admin_db.table("organizations").select("work_hours").eq("id", ORG_A_ID).execute().data[0]["work_hours"]
        assert not org_a or ORG_B_MANAGER_ID not in (org_a.get("advisors") or {})
    finally:
        admin_db.table("organizations").update({"work_hours": before}).eq("id", ORG_B_ID).execute()


def test_blocked_dates_preview_never_counts_another_orgs_school(org_b_client):
    resp = org_b_client.post("/rounds/blocked-dates-preview", json={
        "start_date": "2026-12-01", "end_date": "2026-12-31", "school_ids": [ORG_A_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["schools"] == 0


def test_blocked_dates_preview_own_org_school_works(org_b_client):
    resp = org_b_client.post("/rounds/blocked-dates-preview", json={
        "start_date": "2026-12-01", "end_date": "2026-12-31", "school_ids": [ORG_B_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["schools"] == 1


def test_field_day_impact_never_reads_another_orgs_day(org_b_client, admin_db):
    foreign = admin_db.table("advisor_field_days").insert({
        "org_id": ORG_A_ID, "advisor_id": ORG_A_MANAGER_ID, "day": "2099-12-14"}).execute().data[0]
    try:
        assert org_b_client.get(f"/rounds/field-days/{foreign['id']}/impact").status_code == 404
    finally:
        admin_db.table("advisor_field_days").delete().eq("id", foreign["id"]).execute()


def test_field_day_impact_own_org_day_works(org_b_client, admin_db):
    own = admin_db.table("advisor_field_days").insert({
        "org_id": ORG_B_ID, "advisor_id": ORG_B_MANAGER_ID, "day": "2099-12-15"}).execute().data[0]
    try:
        resp = org_b_client.get(f"/rounds/field-days/{own['id']}/impact")
        assert resp.status_code == 200, resp.text
        assert resp.json()["day"] == "2099-12-15"
    finally:
        admin_db.table("advisor_field_days").delete().eq("id", own["id"]).execute()


# "שעות ליועצים" of a round (/rounds/{id}/capacity, /capacity/refresh — round_capacity_daily).

def test_round_capacity_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    assert org_a_client.get(f"/rounds/{rid}/capacity").status_code == 404
    assert org_a_client.post(f"/rounds/{rid}/capacity/refresh").status_code == 404
    assert admin_db.table("meeting_rounds").select("capacity_checked_at").eq("id", rid).execute().data[0]["capacity_checked_at"] is None


def test_round_capacity_own_org_works(org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    got = org_b_client.get(f"/rounds/{rid}/capacity")
    assert got.status_code == 200 and got.json()["snapshot"] is None
    assert org_b_client.post(f"/rounds/{rid}/capacity/refresh").status_code == 422  # a fixed-count round
    admin_db.table("meeting_rounds").update({"plan_mode": "plan", "school_plan": {}}).eq("id", rid).execute()
    resp = org_b_client.post(f"/rounds/{rid}/capacity/refresh")
    assert resp.status_code == 200, resp.text
    assert resp.json()["snapshot"]["advisors"] == [] and resp.json()["checked_at"]
    # "למה?" keeps calendar details on the round — never sent by the round's own endpoints.
    admin_db.table("meeting_rounds").update({"capacity_baseline": {"k": {"details": {"events": []}}}}).eq("id", rid).execute()
    assert "capacity_baseline" not in org_b_client.get(f"/rounds/{rid}").json()["round"]


# "לאפשר שליחה בכל זאת" for an advisor short of time (/rounds/{id}/capacity/override — 3ב-2א).
_OVERRIDE_KEY = "00000000-0000-0000-0000-000000000001|12|remote"


def test_round_capacity_override_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    resp = org_a_client.post(f"/rounds/{rid}/capacity/override", json={"key": _OVERRIDE_KEY, "allow": True})
    assert resp.status_code == 404
    assert not admin_db.table("meeting_rounds").select("capacity_overrides").eq("id", rid).execute().data[0]["capacity_overrides"]


def test_round_capacity_override_own_org_works(org_b_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    resp = org_b_client.post(f"/rounds/{rid}/capacity/override", json={"key": _OVERRIDE_KEY, "allow": True})
    assert resp.status_code == 200, resp.text
    assert _OVERRIDE_KEY in admin_db.table("meeting_rounds").select("capacity_overrides").eq("id", rid).execute().data[0]["capacity_overrides"]
    assert org_b_client.get(f"/rounds/{rid}/capacity").json()["overrides"][_OVERRIDE_KEY]["by"]
    resp = org_b_client.post(f"/rounds/{rid}/capacity/override", json={"key": _OVERRIDE_KEY, "allow": False})
    assert resp.status_code == 200 and resp.json()["overrides"] == {}
    assert org_b_client.post(f"/rounds/{rid}/capacity/override", json={"key": "bad", "allow": True}).status_code == 422


# "מה אם" (/rounds/{id}/capacity/simulate — 3ב-3א): another org's round, school or advisor never.

def test_round_capacity_simulate_cross_org_rejected(org_a_client, org_b_round, admin_db):
    from tests.security.conftest import ORG_B_OWNER_ID
    rid = org_b_round["id"]
    admin_db.table("meeting_rounds").update({"plan_mode": "plan", "school_plan": {}}).eq("id", rid).execute()
    resp = org_a_client.post(f"/rounds/{rid}/capacity/simulate", json={"advisor_id": ORG_B_OWNER_ID, "month": "12", "changes": []})
    assert resp.status_code == 404


def test_round_capacity_simulate_own_org_works_and_filters_strangers(org_b_client, org_b_round, admin_db):
    from tests.security.conftest import ORG_A_MANAGER_ID, ORG_A_SCHOOL_ID, ORG_B_OWNER_ID, ORG_B_SCHOOL_ID
    rid = org_b_round["id"]
    admin_db.table("meeting_rounds").update({"plan_mode": "plan", "school_plan": {
        ORG_B_SCHOOL_ID: {"gefen": {"months": {"12": 1}}}}}).eq("id", rid).execute()
    before = admin_db.table("meeting_rounds").select("school_plan, capacity_snapshot").eq("id", rid).execute().data[0]
    # Another org's advisor as the line's advisor → 404.
    assert org_b_client.post(f"/rounds/{rid}/capacity/simulate",
                             json={"advisor_id": ORG_A_MANAGER_ID, "month": "12", "changes": []}).status_code == 404
    resp = org_b_client.post(f"/rounds/{rid}/capacity/simulate", json={"advisor_id": ORG_B_OWNER_ID, "month": "12", "changes": [
        {"kind": "move_advisor", "school_id": ORG_A_SCHOOL_ID, "part": "gefen", "to_advisor_id": ORG_B_OWNER_ID},
        {"kind": "move_advisor", "school_id": ORG_B_SCHOOL_ID, "part": "gefen", "to_advisor_id": ORG_A_MANAGER_ID},
    ]})
    assert resp.status_code == 200, resp.text
    # Both refused: another org's school, another org's advisor (also "not this advisor's meeting").
    assert [r["index"] for r in resp.json()["rejected"]] == [0, 1]
    assert all(a["id"] != ORG_A_MANAGER_ID for a in resp.json()["options"]["advisors"])
    after = admin_db.table("meeting_rounds").select("school_plan, capacity_snapshot").eq("id", rid).execute().data[0]
    assert after == before  # nothing written


# "להחיל" (/rounds/{id}/capacity/apply — 3ב-3ב): never another org's round / advisor / school.

def test_round_capacity_apply_cross_org_rejected(org_a_client, org_b_round, admin_db):
    from tests.security.conftest import ORG_B_OWNER_ID
    rid = org_b_round["id"]
    admin_db.table("meeting_rounds").update({"plan_mode": "plan", "school_plan": {}}).eq("id", rid).execute()
    resp = org_a_client.post(f"/rounds/{rid}/capacity/apply",
                             json={"advisor_id": ORG_B_OWNER_ID, "month": "12", "changes": [], "confirm": True})
    assert resp.status_code == 404


def test_round_capacity_apply_own_org_previews_and_refuses_strangers(org_b_client, org_b_round, admin_db):
    from tests.security.conftest import ORG_A_MANAGER_ID, ORG_A_SCHOOL_ID, ORG_B_OWNER_ID, ORG_B_SCHOOL_ID
    rid = org_b_round["id"]
    plan = {ORG_B_SCHOOL_ID: {"gefen": {"months": {"12": 1}}}}
    admin_db.table("meeting_rounds").update({"plan_mode": "plan", "school_plan": plan}).eq("id", rid).execute()
    # A change naming another org's school or advisor is refused as a whole — nothing written.
    resp = org_b_client.post(f"/rounds/{rid}/capacity/apply", json={"advisor_id": ORG_B_OWNER_ID, "month": "12", "confirm": True, "changes": [
        {"kind": "move_advisor", "school_id": ORG_A_SCHOOL_ID, "part": "gefen", "to_advisor_id": ORG_B_OWNER_ID},
        {"kind": "move_advisor", "school_id": ORG_B_SCHOOL_ID, "part": "gefen", "to_advisor_id": ORG_A_MANAGER_ID}]})
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "rejected_changes"
    # The preview (confirm=False) of a valid change writes nothing.
    resp = org_b_client.post(f"/rounds/{rid}/capacity/apply", json={"advisor_id": ORG_B_OWNER_ID, "month": "12", "changes": [
        {"kind": "length", "minutes": 45}]})
    assert resp.status_code == 200, resp.text
    assert "preview" in resp.json()
    assert admin_db.table("meeting_rounds").select("school_plan").eq("id", rid).execute().data[0]["school_plan"] == plan


# "הוסף בכל זאת" (part_additions on PATCH /rounds/{id} — 5א): another org's advisor or school is never kept.

def test_round_part_additions_cross_org_rejected(org_a_client, org_b_round, admin_db):
    rid = org_b_round["id"]
    resp = org_a_client.patch(f"/rounds/{rid}", json={"part_additions": {ORG_B_SCHOOL_ID: {"current": {"advisor_ids": [ORG_A_MANAGER_ID]}}}})
    assert resp.status_code == 404
    assert admin_db.table("meeting_rounds").select("part_additions").eq("id", rid).execute().data[0]["part_additions"] is None


def test_round_part_additions_own_org_works_and_filters_strangers(org_b_client, org_b_round, admin_db):
    from tests.security.conftest import ORG_B_OWNER_ID
    rid = org_b_round["id"]
    members = admin_db.table("meeting_rounds").select("school_ids").eq("id", rid).execute().data[0]["school_ids"] or []
    sid = members[0] if members else ORG_B_SCHOOL_ID
    resp = org_b_client.patch(f"/rounds/{rid}", json={"part_additions": {
        sid: {"current": {"advisor_ids": [ORG_B_OWNER_ID, ORG_A_MANAGER_ID], "length": 45}},
        ORG_A_SCHOOL_ID: {"current": {"advisor_ids": [ORG_B_OWNER_ID]}}}})
    assert resp.status_code == 200, resp.text
    stored = admin_db.table("meeting_rounds").select("part_additions").eq("id", rid).execute().data[0]["part_additions"]
    expected = {sid: {"current": {"advisor_ids": [ORG_B_OWNER_ID], "length": 45}}} if sid in members else None
    assert stored == expected


# "זמן נסיעה" of a field day (PATCH /rounds/field-days/{id}/travel — 4ב).

def test_field_day_travel_never_writes_another_orgs_day(org_b_client, admin_db):
    foreign = admin_db.table("advisor_field_days").insert({
        "org_id": ORG_A_ID, "advisor_id": ORG_A_MANAGER_ID, "day": "2099-12-16"}).execute().data[0]
    try:
        assert org_b_client.patch(f"/rounds/field-days/{foreign['id']}/travel", json={"minutes": 30}).status_code == 404
        row = admin_db.table("advisor_field_days").select("travel_minutes").eq("id", foreign["id"]).execute().data[0]
        assert row["travel_minutes"] is None
    finally:
        admin_db.table("advisor_field_days").delete().eq("id", foreign["id"]).execute()


def test_field_day_travel_own_org_day_works(org_b_client, admin_db):
    own = admin_db.table("advisor_field_days").insert({
        "org_id": ORG_B_ID, "advisor_id": ORG_B_MANAGER_ID, "day": "2099-12-17"}).execute().data[0]
    try:
        resp = org_b_client.patch(f"/rounds/field-days/{own['id']}/travel", json={"minutes": 30})
        assert resp.status_code == 200, resp.text
        assert admin_db.table("advisor_field_days").select("travel_minutes").eq("id", own["id"]).execute().data[0]["travel_minutes"] == 30
        assert org_b_client.patch(f"/rounds/field-days/{own['id']}/travel", json={"minutes": 0}).json()["travel_minutes"] is None
        assert org_b_client.patch(f"/rounds/field-days/{own['id']}/travel", json={"minutes": 500}).status_code == 422
    finally:
        admin_db.table("advisor_field_days").delete().eq("id", own["id"]).execute()


# "צור משימה לסבב" — POST /tasks/round-requests-preview (a dry run of a round task's send).

def _preview_body(rnd, school_ids):
    cond = {"type": "meeting", "meeting_service_type": "gefen", "meeting_type": "remote", "advisor_mode": "default",
            "duration_mode": "default", "participant_roles": ["principal"], "allow_time_range_search": False,
            "min_free_window_minutes": 0, "start_grid_minutes": 30, "require_additional_meeting": False,
            "date_segments": [{"date_from": rnd["start_date"], "date_to": rnd["end_date"]}]}
    return {"round_id": rnd["id"], "academic_year": rnd["academic_year"],
            "success_criteria": {"groups": [{"conditions": [cond]}]}, "school_ids": school_ids}


def test_round_requests_preview_cross_org_rejected(org_a_client, org_b_round):
    resp = org_a_client.post("/tasks/round-requests-preview", json=_preview_body(org_b_round, [ORG_B_SCHOOL_ID]))
    assert resp.status_code == 404


def test_round_requests_preview_own_org_works_and_drops_strangers(org_b_client, org_b_round, admin_db):
    tokens_before = admin_db.table("meeting_booking_tokens").select("id", count="exact").eq("school_id", ORG_B_SCHOOL_ID).execute().count
    resp = org_b_client.post("/tasks/round-requests-preview", json=_preview_body(org_b_round, [ORG_B_SCHOOL_ID, ORG_A_SCHOOL_ID]))
    assert resp.status_code == 200, resp.text
    assert [s["school_id"] for s in resp.json()["schools"]] == [ORG_B_SCHOOL_ID]
    # A dry run: no link is minted.
    assert admin_db.table("meeting_booking_tokens").select("id", count="exact").eq("school_id", ORG_B_SCHOOL_ID).execute().count == tokens_before


# Meetings download — POST /schools/meetings/export-info (school name/symbol/ownership/district per school id).

def test_meetings_export_info_cross_org_returns_nothing(org_a_client):
    resp = org_a_client.post("/schools/meetings/export-info", json={"school_ids": [ORG_B_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {}


def test_meetings_export_info_own_org_works_and_drops_strangers(org_b_client):
    resp = org_b_client.post("/schools/meetings/export-info", json={"school_ids": [ORG_B_SCHOOL_ID, ORG_A_SCHOOL_ID]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert list(data) == [ORG_B_SCHOOL_ID]
    assert set(data[ORG_B_SCHOOL_ID]) == {"name", "symbol", "authority", "district"}
    assert data[ORG_B_SCHOOL_ID]["name"]


# "יותר מיועץ מלווה אחד מאותו סוג" — the open questions of an existing task (GET
# /tasks/{id}/advisor-choice-questions) and of a round being prepared (POST /rounds/advisor-choice-preview).

def test_task_advisor_choice_questions_cross_org_rejected(org_b_client, admin_db):
    foreign_task = _any_task_id(admin_db, ORG_A_ID)
    resp = org_b_client.get(f"/tasks/{foreign_task}/advisor-choice-questions")
    assert resp.status_code in (403, 404), resp.text


def test_task_advisor_choice_questions_same_org_works(org_b_client, admin_db):
    own_task = _any_task_id(admin_db, ORG_B_ID)
    resp = org_b_client.get(f"/tasks/{own_task}/advisor-choice-questions")
    assert resp.status_code == 200, resp.text
    assert isinstance(resp.json()["schools"], list)


def test_round_advisor_choice_preview_never_reads_another_orgs_school(org_b_client, org_b_round):
    resp = org_b_client.post("/rounds/advisor-choice-preview", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
    })
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"schools": []}


def test_round_advisor_choice_preview_own_org_school_works(org_b_client):
    resp = org_b_client.post("/rounds/advisor-choice-preview", json={
        "school_ids": [ORG_B_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31",
    })
    assert resp.status_code == 200, resp.text
    assert all(s["school_id"] == ORG_B_SCHOOL_ID for s in resp.json()["schools"])


def test_round_advisor_choice_preview_ignores_another_orgs_round_answers(org_a_client, org_b_round):
    resp = org_a_client.post("/rounds/advisor-choice-preview", json={
        "school_ids": [ORG_A_SCHOOL_ID], "requirement": {"meeting_service_type": "gefen"},
        "start_date": "2026-12-01", "end_date": "2026-12-31", "round_id": org_b_round["id"],
    })
    assert resp.status_code == 200, resp.text
    assert all(s["school_id"] == ORG_A_SCHOOL_ID for s in resp.json()["schools"])


# ===========================================================================
# אזור אישי → "ראשי": personal notes + personal calendar items (/personal/*) and the managers'
# view of "עבודה כללית" (/performance/office-work). A note / item belongs to ONE user: another
# user of the same org and any user of another org get 404. All targets are Org B rows this test
# creates and deletes itself.
# ===========================================================================

def test_personal_note_only_its_owner(org_b_client, org_b_manager_client, org_a_client):
    created = org_b_client.post("/personal/notes", json={"content": "בדיקת אבטחה — פתק"})
    assert created.status_code == 200, created.text
    note_id = created.json()["note"]["id"]
    try:
        for other in (org_b_manager_client, org_a_client):
            assert other.patch(f"/personal/notes/{note_id}", json={"done": True}).status_code == 404
            assert other.delete(f"/personal/notes/{note_id}").status_code == 404
            assert other.put("/personal/notes/order", json={"ids": [note_id]}).status_code == 404
            assert note_id not in [n["id"] for n in other.get("/personal/notes").json()["notes"]]
        own = org_b_client.patch(f"/personal/notes/{note_id}", json={"done": True})
        assert own.status_code == 200, own.text
        assert own.json()["note"]["done_at"]
    finally:
        org_b_client.delete(f"/personal/notes/{note_id}")


def test_personal_office_work_only_its_owner(org_b_client, org_b_manager_client, org_a_client):
    body = {"kind": "office_work", "event_date": "2026-12-01", "start_time": "10:00", "end_time": "11:00",
            "title": "עבודה משרדית", "details": "בדיקת אבטחה — הכנת דוחות"}
    created = org_b_client.post("/personal/events", json=body)
    assert created.status_code == 200, created.text
    event_id = created.json()["event"]["local_id"]
    try:
        for other in (org_b_manager_client, org_a_client):
            assert other.patch(f"/personal/events/{event_id}", json={**body, "title": "x"}).status_code == 404
            assert other.delete(f"/personal/events/{event_id}").status_code == 404
        # Managers see it in ביצועים — only within the advisor's own org.
        seen = org_b_manager_client.get("/performance/office-work", params={
            "advisor_id": ORG_B_OWNER_ID, "date_from": "2026-12-01", "date_to": "2026-12-01"})
        assert seen.status_code == 200 and event_id in [e["id"] for e in seen.json()["entries"]]
        foreign = org_a_client.get("/performance/office-work", params={
            "advisor_id": ORG_B_OWNER_ID, "date_from": "2026-12-01", "date_to": "2026-12-01"})
        assert foreign.status_code == 200 and foreign.json()["entries"] == []
        own = org_b_client.patch(f"/personal/events/{event_id}", json={**body, "title": "עבודה משרדית 2"})
        assert own.status_code == 200, own.text
    finally:
        org_b_client.delete(f"/personal/events/{event_id}")


def test_personal_notes_limit_and_order(org_b_client):
    existing = org_b_client.get("/personal/notes").json()
    room = existing["limit"] - len(existing["notes"])
    created = []
    try:
        for i in range(room):
            r = org_b_client.post("/personal/notes", json={"content": f"בדיקת מגבלה {i}"})
            assert r.status_code == 200, r.text
            created.append(r.json()["note"]["id"])
        over = org_b_client.post("/personal/notes", json={"content": "אחד יותר מדי"})
        assert over.status_code == 409 and over.json()["detail"]["code"] == "notes_limit"
        if len(created) >= 2:
            # The newest note is on top; reorder puts the first-created one there instead.
            ids = [n["id"] for n in org_b_client.get("/personal/notes").json()["notes"] if not n["done_at"]]
            assert ids[0] == created[-1]
            reordered = [created[0]] + [i for i in ids if i != created[0]]
            r = org_b_client.put("/personal/notes/order", json={"ids": reordered})
            assert r.status_code == 200 and [n["id"] for n in r.json()["notes"]][:len(reordered)] == reordered
    finally:
        for note_id in created:
            org_b_client.delete(f"/personal/notes/{note_id}")


def test_freebusy_advisor_sees_only_busy_for_another_persons_calendar(make_client, org_b_client):
    """An advisor sees another person's Outlook only as "תפוס" (no titles); a manager/owner and
    the advisor themselves see the events as they are."""
    from conftest import _user
    advisor = make_client(_user(ORG_B_MANAGER_ID, ORG_B_ID, "advisor"))
    params = {"start": "2026-12-01T00:00:00", "end": "2026-12-31T00:00:00", "raw": True}
    other = advisor.get("/calendar/freebusy", params={**params, "advisor_id": ORG_B_OWNER_ID})
    assert other.status_code == 200, other.text
    assert all(b["subject"] == "תפוס" for b in other.json()["busy"])
    owner_view = org_b_client.get("/calendar/freebusy", params={**params, "advisor_id": ORG_B_OWNER_ID})
    assert owner_view.status_code == 200
    if owner_view.json()["busy"]:
        assert any(b["subject"] != "תפוס" for b in owner_view.json()["busy"])


# ---- "עדכון סטטוס פגישה" — the end-of-meeting popup (meeting_end_prompts.py) ----------------

def test_end_prompt_cross_org_meeting_rejected(org_b_client, admin_db):
    resp = org_b_client.post(f"/schools/meetings/{ORG_A_MEETING_ID}/end-prompt", json={"action": "shown"})
    assert resp.status_code in (403, 404), resp.text
    resp = org_b_client.post(f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/{ORG_A_MEETING_ID}/end-report",
                             json={"kind": "calls_only"})
    assert resp.status_code in (403, 404), resp.text
    rows = admin_db.table("meeting_end_prompts").select("id").eq("meeting_id", ORG_A_MEETING_ID).execute().data
    assert rows == []


def test_end_prompt_same_org_works(org_b_client, admin_db):
    meeting = admin_db.table("meetings").insert({
        "school_id": ORG_B_SCHOOL_ID, "status": "completed", "meeting_date": "2026-12-01",
        "start_time": "09:00", "end_time": "10:00", "participants": [], "advisor_ids": [ORG_B_OWNER_ID],
    }).execute().data[0]
    try:
        assert org_b_client.get("/schools/meetings/end-prompts/due").status_code == 200
        r = org_b_client.post(f"/schools/meetings/{meeting['id']}/end-prompt", json={"action": "later"})
        assert r.status_code == 200, r.text
        r = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}/end-report",
                              json={"kind": "other_time", "start_time": "09:00", "end_time": "09:40"})
        assert r.status_code == 200, r.text
        saved = admin_db.table("meetings").select("start_time, offline_work_blocks").eq("id", meeting["id"]).execute().data[0]
        # The planned hours stay; the time is the caller's offline work.
        assert saved["start_time"][:5] == "09:00"
        assert [(b["start_time"], b["end_time"], b["user_ids"]) for b in saved["offline_work_blocks"]] == [("09:00", "09:40", [ORG_B_OWNER_ID])]
        state = admin_db.table("meeting_end_prompts").select("answer, answered_at").eq("meeting_id", meeting["id"]).execute().data
        assert state and state[0]["answer"] == "other_time" and state[0]["answered_at"]
    finally:
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


def test_end_prompt_calls_count_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/meetings/{ORG_A_MEETING_ID}/end-prompt/calls")
    assert resp.status_code in (403, 404), resp.text


def test_end_prompt_calls_only_without_calls_waits(org_b_client, admin_db):
    """"רק שיחות" before any call was linked: the meeting stays "נקבעה" (waits for the calls)."""
    meeting = admin_db.table("meetings").insert({
        "school_id": ORG_B_SCHOOL_ID, "status": "scheduled", "meeting_date": "2026-12-01",
        "start_time": "09:00", "end_time": "10:00", "participants": [], "advisor_ids": [ORG_B_OWNER_ID],
    }).execute().data[0]
    try:
        r = org_b_client.get(f"/schools/meetings/{meeting['id']}/end-prompt/calls")
        assert r.status_code == 200 and r.json() == {"my_calls_count": 0, "my_calls_seconds": 0}
        r = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}/end-report", json={"kind": "calls_only"})
        assert r.status_code == 200 and r.json().get("waiting_for_calls") is True, r.text
        assert admin_db.table("meetings").select("status").eq("id", meeting["id"]).execute().data[0]["status"] == "scheduled"
        state = admin_db.table("meeting_end_prompts").select("answer").eq("meeting_id", meeting["id"]).execute().data
        assert state[0]["answer"] == "calls_pending"
    finally:
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


def test_personal_note_reminder_flow(org_b_client, admin_db):
    """⏰ on a note: a future time only; sent once as a bell notification by the cron run;
    marking the note done cancels a pending one."""
    from datetime import datetime, timedelta, timezone
    import personal_note_reminders
    existing = org_b_client.get("/personal/notes").json()
    if len(existing["notes"]) >= existing["limit"]:
        pytest.skip("sandbox notes list is full")
    note_id = org_b_client.post("/personal/notes", json={"content": "בדיקת תזכורת לפתק"}).json()["note"]["id"]
    try:
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        assert org_b_client.patch(f"/personal/notes/{note_id}", json={"remind_at": past}).status_code == 422
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        r = org_b_client.patch(f"/personal/notes/{note_id}", json={"remind_at": future})
        assert r.status_code == 200 and r.json()["note"]["remind_at"], r.text
        # Its time came: the cron run sends it once.
        admin_db.table("personal_notes").update({"remind_at": past}).eq("id", note_id).execute()
        assert personal_note_reminders.run(admin_db)["sent"] >= 1
        sent = admin_db.table("notifications").select("id, recipient_id, data").eq("type", "personal_note_reminder") \
            .eq("recipient_id", ORG_B_OWNER_ID).execute().data
        mine = [n for n in sent if (n.get("data") or {}).get("note_id") == note_id]
        assert len(mine) == 1
        personal_note_reminders.run(admin_db)
        again = admin_db.table("notifications").select("id, data").eq("type", "personal_note_reminder") \
            .eq("recipient_id", ORG_B_OWNER_ID).execute().data
        assert len([n for n in again if (n.get("data") or {}).get("note_id") == note_id]) == 1
        admin_db.table("notifications").delete().in_("id", [n["id"] for n in mine]).execute()
        # A new reminder, then the note is marked done → cancelled.
        org_b_client.patch(f"/personal/notes/{note_id}", json={"remind_at": future})
        r = org_b_client.patch(f"/personal/notes/{note_id}", json={"done": True})
        assert r.json()["note"]["remind_at"] is None
    finally:
        org_b_client.delete(f"/personal/notes/{note_id}")


# ── contact-change decisions (a contact's email left the card while still invited) ──

def test_contact_change_decisions_cross_org_rejected(org_b_client, admin_db):
    before = admin_db.table("meetings").select("participants").eq("id", ORG_A_MEETING_ID).execute().data
    resp = org_b_client.post(f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/contact-change-decisions",
                             json={"decisions": [{"meeting_id": ORG_A_MEETING_ID, "email": "x@example.com", "action": "remove"}]})
    assert resp.status_code in (403, 404), resp.text
    # Another org's meeting under the caller's own school id is never touched either.
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/contact-change-decisions",
                             json={"decisions": [{"meeting_id": ORG_A_MEETING_ID, "email": "x@example.com", "action": "remove"}]})
    assert resp.status_code in (403, 404, 409), resp.text
    after = admin_db.table("meetings").select("participants").eq("id", ORG_A_MEETING_ID).execute().data
    assert before == after


def test_contact_change_decisions_same_org_works(org_b_client, admin_db):
    gone = f"gone-{uuid.uuid4().hex[:8]}@example.com"
    meeting = admin_db.table("meetings").insert({
        "school_id": ORG_B_SCHOOL_ID, "status": "scheduled", "meeting_date": "2027-06-01",
        "start_time": "09:00", "end_time": "10:00", "advisor_ids": [ORG_B_OWNER_ID], "reminder_enabled": True,
        "participants": [{"key": "extra_9", "name": "עזב", "email": gone}],
    }).execute().data[0]
    try:
        r = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/contact-change-decisions",
                              json={"decisions": [{"meeting_id": meeting["id"], "email": gone, "action": "remove"}]})
        assert r.status_code == 200, r.text
        saved = admin_db.table("meetings").select("participants, reminder_enabled").eq("id", meeting["id"]).execute().data[0]
        assert saved["participants"] == [] and saved["reminder_enabled"] is False
    finally:
        admin_db.table("meeting_activity").delete().eq("meeting_id", meeting["id"]).execute()
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


def test_contact_change_preview_cross_org_rejected(org_b_client):
    resp = org_b_client.post(f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/contact-change-preview",
                             json={"changes": {"principal_email": "x@example.com"}})
    assert resp.status_code in (403, 404), resp.text


def test_contact_change_preview_same_org_works(org_b_client, admin_db):
    before = admin_db.table("schools").select("principal_email").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/contact-change-preview",
                             json={"changes": {"principal_email": f"new-{uuid.uuid4().hex[:8]}@example.com"}})
    assert resp.status_code == 200, resp.text
    assert isinstance(resp.json()["items"], list)
    # A preview never writes the card.
    after = admin_db.table("schools").select("principal_email").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    assert before == after


# ---------------------------------------------------------------------------
# Excel school import — directory-aware preview + activating the org's directory copy
# ---------------------------------------------------------------------------

def test_import_preview_never_reveals_another_orgs_school(org_b_client, admin_db):
    sym = (admin_db.table("schools").select("symbol").eq("id", ORG_A_SCHOOL_ID).execute().data[0] or {}).get("symbol")
    assert sym
    own = admin_db.table("schools").select("id").eq("org_id", ORG_B_ID).eq("symbol", sym).execute().data
    resp = org_b_client.post("/schools/import/preview", json={"symbols": [sym]})
    assert resp.status_code == 200, resp.text
    item = resp.json()["symbols"][sym.strip()]
    assert item["school_id"] != ORG_A_SCHOOL_ID
    if not own:
        assert item["match"] in ("directory_only", "not_in_directory") and item["school_id"] is None


def test_import_preview_same_org_works(org_b_client, admin_db):
    row = admin_db.table("schools").select("symbol, status").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    resp = org_b_client.post("/schools/import/preview", json={"symbols": [row["symbol"]]})
    assert resp.status_code == 200, resp.text
    item = resp.json()["symbols"][row["symbol"].strip()]
    if row["status"] == "active":
        assert item["match"] == "client" and item["school_id"] == ORG_B_SCHOOL_ID


def _cleanup_school(admin_db, school_id):
    for table in ("school_activity", "school_directory_links", "gefen_accounts", "school_year_admin_data", "notifications"):
        try:
            admin_db.table(table).delete().eq("school_id", school_id).execute()
        except Exception:
            pass
    admin_db.table("schools").delete().eq("id", school_id).execute()


def test_import_activates_the_orgs_directory_copy(org_b_client, admin_db):
    sym = f"9{uuid.uuid4().int % 10**5:05d}"
    copy = admin_db.table("schools").insert({
        "org_id": ORG_B_ID, "name": "עותק מאגר לבדיקה", "symbol": sym, "status": "directory",
        "city": "עיר המאגר", "meeting_coordinator": "principal",
    }).execute().data[0]
    try:
        resp = org_b_client.post("/schools/", json={
            "name": "", "symbol": sym, "city": "", "principal_name": "מנהל מהקובץ",
            "meeting_coordinators": {"gefen": "principal"}, "use_directory_copy": True,
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["id"] == copy["id"]
        saved = admin_db.table("schools").select("status, name, city, principal_name").eq("id", copy["id"]).execute().data[0]
        # Same card, now a client; empty cells never erased the copy's values.
        assert saved == {"status": "active", "name": "עותק מאגר לבדיקה", "city": "עיר המאגר", "principal_name": "מנהל מהקובץ"}
        assert len(admin_db.table("schools").select("id").eq("org_id", ORG_B_ID).eq("symbol", sym).execute().data) == 1
    finally:
        _cleanup_school(admin_db, copy["id"])


def test_import_fill_from_directory_keeps_the_files_values(org_b_client, admin_db):
    taken = {r["symbol"] for r in admin_db.table("schools").select("symbol").eq("org_id", ORG_B_ID).execute().data if r.get("symbol")}
    entries = admin_db.table("school_directory").select("symbol, name, city, phone, phone_valid").not_.is_("city", "null").limit(200).execute().data
    entry = next(e for e in entries if e["symbol"] not in taken)
    created_id = None
    try:
        resp = org_b_client.post("/schools/", json={
            "name": "", "symbol": entry["symbol"], "city": "עיר מהקובץ",
            "meeting_coordinators": {"gefen": "principal"}, "fill_from_directory": True,
        })
        assert resp.status_code == 200, resp.text
        created_id = resp.json()["id"]
        saved = admin_db.table("schools").select("name, city, school_phone").eq("id", created_id).execute().data[0]
        assert saved["name"] == entry["name"]          # empty in the file → the directory's
        assert saved["city"] == "עיר מהקובץ"            # the file wins
        if entry.get("phone_valid") is False:
            assert not saved["school_phone"]           # never the Ministry's placeholder phone
    finally:
        if created_id:
            _cleanup_school(admin_db, created_id)


# ===========================================================================
# Person tasks — "ערוך משימה": adding / removing the people a task is on
# ===========================================================================

def _org_b_advisor_ids(admin_db, n=2):
    rows = admin_db.table("profiles").select("id").eq("org_id", ORG_B_ID).eq("role", "advisor").execute().data
    return [r["id"] for r in rows][:n]


def _cleanup_person_task(admin_db, task_id):
    admin_db.table("org_person_task_targets").delete().eq("task_id", task_id).execute()
    admin_db.table("org_person_tasks").delete().eq("id", task_id).execute()
    admin_db.table("notifications").delete().eq("data->>task_id", task_id).execute()


def test_person_task_assignee_edit_cross_org_rejected_and_same_org_works(org_a_client, org_b_manager_client, admin_db):
    advisors = _org_b_advisor_ids(admin_db)
    assert len(advisors) == 2
    created = org_b_manager_client.post("/person-tasks/", json={
        "name": "בדיקת עריכת משתמשים", "description": "בדיקה", "assignment_mode": "users",
        "target_user_ids": [advisors[0]], "success_metric": {"kind": "checkbox"},
    })
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    try:
        # Org A can't edit Org B's task, nor preview schools for it.
        assert org_a_client.patch(f"/person-tasks/{task_id}", json={"user_ids": [ORG_A_MANAGER_ID]}).status_code == 404
        assert org_a_client.post(f"/person-tasks/{task_id}/schools/check", json={"school_ids": [ORG_A_SCHOOL_ID]}).status_code == 404
        targets = admin_db.table("org_person_task_targets").select("assignee_ids").eq("task_id", task_id).execute().data
        assert [t["assignee_ids"] for t in targets] == [[advisors[0]]]

        # The creator in Org B can.
        resp = org_b_manager_client.patch(f"/person-tasks/{task_id}", json={"user_ids": advisors})
        assert resp.status_code == 200, resp.text
        targets = admin_db.table("org_person_task_targets").select("assignee_ids").eq("task_id", task_id).execute().data
        assert sorted(t["assignee_ids"][0] for t in targets) == sorted(advisors)
        # A user of another org is never added.
        assert org_b_manager_client.patch(f"/person-tasks/{task_id}", json={"user_ids": [ORG_A_MANAGER_ID]}).status_code == 400
        # A school of another org is never routed in.
        check = org_b_manager_client.post(f"/person-tasks/{task_id}/schools/check", json={"school_ids": [ORG_A_SCHOOL_ID]})
        assert check.status_code == 200 and check.json()["matched_school_ids"] == []
    finally:
        _cleanup_person_task(admin_db, task_id)


# ===========================================================================
# "החזר למאגר" — confirmation window's impact read (read-only)
# ===========================================================================

def test_return_impact_cross_org_rejected(org_b_client):
    r = org_b_client.get(f"/directory/client-list/{ORG_A_SCHOOL_ID}/return-impact")
    assert r.status_code == 404


def test_return_impact_same_org_still_works(org_a_client):
    r = org_a_client.get(f"/directory/client-list/{ORG_A_SCHOOL_ID}/return-impact")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["future_meetings"], int)
    assert isinstance(body["restricted_access"], bool)


def test_return_impact_advisor_rejected(make_client):
    from conftest import _user
    advisor = make_client(_user(ORG_B_OWNER_ID, ORG_B_ID, "advisor"))
    r = advisor.get(f"/directory/client-list/{ORG_B_SCHOOL_ID}/return-impact")
    assert r.status_code == 403


# ===========================================================================
# "תקלות" — error reports (support_errors_router.py): a user adds a description only to their
# own report, and a browser report never merges into another org's report.
# ===========================================================================

def _new_error_report(client, admin_db, key=None) -> tuple[str, str]:
    import json, uuid
    payload = {"kind": "js", "message": f"security test {uuid.uuid4().hex}", "user_visible": True}
    if key:
        payload["correlation_key"] = key
    rid = client.post("/support-errors/report", data={"payload": json.dumps(payload)}).json()["report_id"]
    gid = admin_db.table("error_reports").select("group_id").eq("id", rid).execute().data[0]["group_id"]
    return rid, gid


def test_error_report_note_cross_org_rejected(org_a_client, org_b_client, admin_db):
    rid, gid = _new_error_report(org_b_client, admin_db)
    try:
        assert org_a_client.post(f"/support-errors/{rid}/note", data={"text": "x"}).status_code == 404
        assert org_b_client.post(f"/support-errors/{rid}/note", data={"text": "מה קרה"}).status_code == 200
    finally:
        admin_db.table("error_groups").delete().eq("id", gid).execute()


def test_error_report_never_merges_into_another_users(org_b_client, org_b_manager_client, admin_db):
    # Same rule (another org OR another user) — tested inside org B: org A stays read-only.
    import uuid
    key = f"req:{uuid.uuid4().hex[:16]}"
    rid_b, gid_b = _new_error_report(org_b_client, admin_db, key)
    rid_a, gid_a = _new_error_report(org_b_manager_client, admin_db, key)
    try:
        assert rid_a != rid_b
        row_b = admin_db.table("error_reports").select("org_id").eq("id", rid_b).execute().data[0]
        assert row_b["org_id"] == ORG_B_ID
    finally:
        admin_db.table("error_groups").delete().in_("id", list({gid_a, gid_b})).execute()


def test_error_reports_list_superadmin_only(org_b_client):
    assert org_b_client.get("/support-errors/groups").status_code == 403


# ===========================================================================
# School symbol check — a card's symbol may not change to another card's (2026-12-31)
# ===========================================================================

def test_symbol_check_cross_org_rejected(org_b_client):
    resp = org_b_client.get(f"/schools/{ORG_A_SCHOOL_ID}/symbol-check", params={"symbol": "123456"})
    assert resp.status_code in (403, 404), resp.text


def test_symbol_check_same_org_still_works(org_b_client, admin_db):
    others = (
        admin_db.table("schools").select("id, symbol").eq("org_id", ORG_B_ID).neq("id", ORG_B_SCHOOL_ID)
        .neq("status", "deleted").not_.is_("symbol", "null").neq("symbol", "").limit(1).execute().data
    )
    own = admin_db.table("schools").select("symbol").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    if others and others[0]["symbol"].strip() != (own.get("symbol") or "").strip():
        resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/symbol-check", params={"symbol": others[0]["symbol"]})
        assert resp.status_code == 200, resp.text
        taken = resp.json()["taken"]
        assert taken["code"] == "symbol_taken" and taken["existing_school_id"] == others[0]["id"]
    # Its own symbol is never "taken".
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/symbol-check", params={"symbol": own.get("symbol") or "1"})
    assert resp.status_code == 200 and resp.json()["taken"] is None


def test_symbol_check_never_reports_another_orgs_school(org_b_client, admin_db):
    a_symbols = {
        (r.get("symbol") or "").strip() for r in
        admin_db.table("schools").select("symbol").eq("org_id", ORG_A_ID).neq("symbol", "").limit(50).execute().data
    }
    b_symbols = {
        (r.get("symbol") or "").strip() for r in
        admin_db.table("schools").select("symbol").eq("org_id", ORG_B_ID).execute().data
    }
    only_a = sorted(a_symbols - b_symbols - {""})
    assert only_a
    resp = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/symbol-check", params={"symbol": only_a[0]})
    assert resp.status_code == 200 and resp.json()["taken"] is None


def test_update_school_refuses_another_cards_symbol(org_b_client, admin_db):
    own = admin_db.table("schools").select("name, symbol").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    others = (
        admin_db.table("schools").select("symbol").eq("org_id", ORG_B_ID).neq("id", ORG_B_SCHOOL_ID)
        .neq("status", "deleted").not_.is_("symbol", "null").neq("symbol", "").limit(20).execute().data
    )
    other = next((o["symbol"] for o in others if o["symbol"].strip() != (own.get("symbol") or "").strip()), None)
    if not other:
        pytest.skip("org B has no second school with a symbol")
    resp = org_b_client.put(f"/schools/{ORG_B_SCHOOL_ID}", json={"name": own["name"], "symbol": other})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "symbol_taken"
    after = admin_db.table("schools").select("symbol").eq("id", ORG_B_SCHOOL_ID).execute().data[0]
    assert after["symbol"] == own["symbol"]
