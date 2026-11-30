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
