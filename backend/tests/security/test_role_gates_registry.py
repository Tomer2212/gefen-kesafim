"""Every endpoint that checks the caller's role is written down in role_gated_endpoints.py
with a reason — so an endpoint added to a grantable ניהול tab can't silently keep a role-only
check that refuses an advisor granted that tab ("הרשאות ניהול", 2026-12-28).

Static: reads the handlers' source, makes no request.
"""
import inspect
import re
import sys

from fastapi.routing import APIRoute

from main import app
from role_gated_endpoints import ROLE_GATED_ENDPOINTS

# user["role"] not in ("owner", ...) / not in _MANAGER_ROLES / user.get("role") != "owner"
ROLE_CHECK = re.compile(
    r"""role["']\)?\]?\s*(?:not\s+in\s*(?:\(\s*["']owner|_MANAGER_ROLES)|!=\s*["'](?:owner|manager)["'])"""
)
# if … user["role"] == "advisor":  raise HTTPException(status_code=403 …) — the same gate, inverted
ADVISOR_REFUSAL = re.compile(
    r"""role["']\)?\]?\s*==\s*["']advisor["'](?:(?!\belse\b)[^\n])*:\s*\n\s*raise HTTPException\(\s*status_code=403"""
)


def _role_helpers() -> set[str]:
    """Router helpers (`_require_manager`, `_require_owner`, …) whose opening lines refuse by
    role with a 403."""
    names = set()
    for mod_name, mod in list(sys.modules.items()):
        if not mod_name.startswith("routers."):
            continue
        for name, fn in vars(mod).items():
            if not (inspect.isfunction(fn) and fn.__module__ == mod_name and name.startswith("_")):
                continue
            try:
                src = inspect.getsource(fn)
            except (OSError, TypeError):
                continue
            if ROLE_CHECK.search("\n".join(src.split("\n")[:12])) and "403" in src:
                names.add(name)
    return names


def _role_checked_endpoints() -> dict[str, str]:
    helpers = _role_helpers()
    found = {}
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        src = inspect.getsource(route.endpoint)
        hit = (bool(ROLE_CHECK.search(src)) or bool(ADVISOR_REFUSAL.search(src))
               or any(re.search(rf"\b{h}\(", src) for h in helpers))
        if hit:
            for method in route.methods:
                found[f"{method} {route.path}"] = f"{route.endpoint.__module__}.{route.endpoint.__name__}"
    return found


def test_every_role_check_is_registered():
    found = _role_checked_endpoints()
    missing = sorted(k for k in found if k not in ROLE_GATED_ENDPOINTS)
    assert not missing, (
        "These endpoints check the caller's role but aren't in role_gated_endpoints.py. "
        "If a grantable ניהול tab uses one, check admin_access instead; if it really is "
        "owner/manager only, list it there with the reason:\n"
        + "\n".join(f"  {k}  ({found[k]})" for k in missing)
    )


def test_registry_has_no_stale_entries():
    found = _role_checked_endpoints()
    stale = sorted(k for k in ROLE_GATED_ENDPOINTS if k not in found)
    assert not stale, (
        "Listed in role_gated_endpoints.py but no longer checks the role (or no longer exists) — "
        "remove it:\n" + "\n".join(f"  {k}" for k in stale)
    )


def test_every_entry_has_a_reason():
    assert all(isinstance(v, str) and v.strip() for v in ROLE_GATED_ENDPOINTS.values())
