"""Shared test setup. Keeps tests from counting fake sends in the live email_send_log (a test
that runs the real send_resend_email with a mocked Resend would otherwise insert a row whenever
the environment has real Supabase credentials, e.g. next to tests/security)."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture(autouse=True)
def _no_live_email_send_log(request, monkeypatch):
    if request.node.get_closest_marker("real_record_send"):
        return
    import email_resend
    monkeypatch.setattr(email_resend, "_record_send", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _no_live_error_reports(request, monkeypatch):
    """A test that makes an endpoint crash must not store an error report or email support
    (error_reports.py) — only tests marked real_error_reports do, with a fake send."""
    if request.node.get_closest_marker("real_error_reports"):
        return
    import error_reports
    monkeypatch.setattr(error_reports, "record_and_schedule", lambda *_a, **_k: None)
    monkeypatch.setattr(error_reports, "_send", lambda *_a, **_k: None)
    # Background senders would outlive the test (and its fake _send) — never start them.
    monkeypatch.setattr(error_reports, "flush_async", lambda *_a, **_k: None)
    monkeypatch.setattr(error_reports, "send_note_email_async", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _no_live_directory_missing(request, monkeypatch):
    """A test that creates a school (or changes its symbol) in a real org must not email support
    about a symbol the directory doesn't know (directory_missing.py)."""
    if request.node.get_closest_marker("real_directory_missing"):
        return
    import directory_missing
    monkeypatch.setattr(directory_missing, "after_school_saved", lambda *_a, **_k: None)
    monkeypatch.setattr(directory_missing, "send_in_background", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _fresh_permission_cache():
    """Tests write permission rows straight to the DB (and switch a user's role between tests),
    so no test may see another test's cached _check_permission answer. Only when the router is
    already imported — pure unit tests must not pay for (or depend on) importing it."""
    def _clear():
        module = sys.modules.get("routers.schools_router")
        if module is not None:
            module.invalidate_permission_cache()
    _clear()
    yield
    _clear()


def pytest_configure(config):
    config.addinivalue_line("markers", "real_record_send: run email_resend._record_send itself (with a fake db)")
    config.addinivalue_line("markers", "real_error_reports: store error reports for real (the email send stays faked)")
    config.addinivalue_line("markers", "real_directory_missing: run directory_missing.after_school_saved itself (fake db, no background send)")
