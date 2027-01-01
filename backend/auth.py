import hashlib
import json
import logging
import os
import threading
import time
import urllib.request
import uuid

logger = logging.getLogger(__name__)
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import support_mode
from supabase_client import get_admin_client, reset_admin_client

_security = HTTPBearer()

# ---------------------------------------------------------------------------
# JWKS cache — public key fetched once from Supabase, refreshed every hour
# ---------------------------------------------------------------------------
_jwks_key = None
_jwks_fetched_at = 0.0
_JWKS_TTL = 3600
_jwks_lock = threading.Lock()  # prevents concurrent fetches on cold start


def _get_public_key():
    """Fetch (and cache) the active signing public key from Supabase's JWKS endpoint."""
    global _jwks_key, _jwks_fetched_at
    now = time.monotonic()
    if _jwks_key and (now - _jwks_fetched_at) < _JWKS_TTL:
        return _jwks_key

    with _jwks_lock:
        # Re-check after acquiring lock — another thread may have fetched it already
        now = time.monotonic()
        if _jwks_key and (now - _jwks_fetched_at) < _JWKS_TTL:
            return _jwks_key

        supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
        jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"

        try:
            with urllib.request.urlopen(jwks_url, timeout=10) as resp:
                jwks = json.loads(resp.read())
            key_data = jwks["keys"][0]
            from jwt.algorithms import ECAlgorithm
            _jwks_key = ECAlgorithm.from_jwk(json.dumps(key_data))
            _jwks_fetched_at = now
        except Exception as exc:
            if _jwks_key:
                # Return stale key rather than crashing on a transient network hiccup
                return _jwks_key
            raise RuntimeError(f"Could not fetch Supabase JWKS: {exc}")

    return _jwks_key


# ---------------------------------------------------------------------------
# Profile cache — avoid a DB round-trip on every request
# ---------------------------------------------------------------------------
_profile_cache: dict = {}
_PROFILE_TTL = 300  # 5 minutes


def _get_profile(user_id: str) -> dict:
    now = time.monotonic()
    cached = _profile_cache.get(user_id)
    if cached and (now - cached["_cached_at"]) < _PROFILE_TTL:
        return cached

    for attempt in range(2):
        try:
            db = get_admin_client()
            profile = (
                db.table("profiles")
                .select("role, full_name, gender, birth_date, avatar_storage_key, org_id, status, is_superadmin, onboarding_dismissed, notification_preferences, work_phone, control_domains, control_domain_levels, mfa_enabled")
                .eq("id", user_id)
                .single()
                .execute()
            )
            d = profile.data or {}
            result = {
                "role": d.get("role", "advisor"),
                "full_name": d.get("full_name", ""),
                "gender": d.get("gender"),
                "birth_date": d.get("birth_date"),
                "avatar_storage_key": d.get("avatar_storage_key"),
                "org_id": d.get("org_id"),
                "status": d.get("status", "active"),
                "is_superadmin": bool(d.get("is_superadmin", False)),
                "onboarding_dismissed": d.get("onboarding_dismissed") or {},
                "notification_preferences": d.get("notification_preferences") or {"meeting_reminder": True, "meeting_reminder_minutes": 10},
                "work_phone": d.get("work_phone"),
                "control_domains": d.get("control_domains") or [],
                "control_domain_levels": d.get("control_domain_levels") or {},
                "mfa_enabled": bool(d.get("mfa_enabled", False)),
                "_cached_at": time.monotonic(),
            }
            _profile_cache[user_id] = result
            return result
        except Exception as exc:
            if attempt == 0:
                logger.warning("_get_profile attempt 1 failed for %s: %s — resetting and retrying", user_id, exc)
                reset_admin_client()
                time.sleep(0.05)
                fresh = _profile_cache.get(user_id)
                if fresh:
                    return fresh
            else:
                logger.warning("_get_profile failed after 2 attempts for %s: %s", user_id, exc)
                fresh = _profile_cache.get(user_id)
                if fresh:
                    return fresh
                return {"role": "advisor", "full_name": "", "gender": None, "birth_date": None, "avatar_storage_key": None, "org_id": None, "status": "active", "is_superadmin": False, "onboarding_dismissed": {}, "notification_preferences": {"meeting_reminder": True, "meeting_reminder_minutes": 10}, "work_phone": None, "control_domains": [], "control_domain_levels": {}, "mfa_enabled": False, "_cached_at": time.monotonic()}


def invalidate_profile_cache(user_id: str) -> None:
    """Call after changing a user's role so the new role takes effect immediately."""
    _profile_cache.pop(user_id, None)


# ---------------------------------------------------------------------------
# Device-session revocation cache — lets an owner/manager remotely disconnect
# a forgotten login (e.g. on a school's computer) in near real time, without
# a DB round-trip on every single request. Every path that revokes or
# re-registers a session clears it (invalidate_device_cache / clear_device_cache),
# so a disconnect made through the app applies at once; the TTL only bounds a
# change made outside this process (a manual DB edit). Was 5 s — ~66k
# user_sessions lookups/day, ~10% of Supabase log ingestion. A revoked device
# never comes back under the same id (the browser drops it on device_revoked),
# so caching "revoked" is always safe.
# ---------------------------------------------------------------------------
_device_revoked_cache: dict = {}  # (device_id, user_id) -> (revoked, monotonic time, ttl)
_DEVICE_CACHE_TTL = 60  # seconds
# A fail-open answer (lookup failed) keeps the old 5 s: not trusted for a minute, but during
# an outage each request must not wait out its own 3 s query timeout either.
_DEVICE_FAILED_LOOKUP_TTL = 5  # seconds
_device_cache_gen = 0
_device_cache_lock = threading.Lock()


def _is_device_revoked(device_id: str, user_id: str) -> bool:
    # Keyed by (device_id, user_id) — the same browser/device_id can belong to
    # several different users over time (shared computer, account switching),
    # each tracked as its own row; see user_sessions_device_user_unique.
    cache_key = (device_id, user_id)
    cached = _device_revoked_cache.get(cache_key)
    if cached and (time.monotonic() - cached[1]) < cached[2]:
        return cached[0]
    gen = _device_cache_gen
    ttl = _DEVICE_CACHE_TTL

    try:
        db = get_admin_client()
        # NOTE: not .maybe_single() — the installed postgrest-py raises APIError
        # ("Missing response") on a legitimate 0-row result instead of returning
        # data=None, which happens for every device_id not yet registered.
        res = (
            db.table("user_sessions")
            .select("revoked_at")
            .eq("device_id", device_id)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        row = rows[0] if rows else None
        # Row missing (not yet registered by /sessions/register) — don't block it.
        revoked = bool(row and row.get("revoked_at"))
    except Exception as exc:
        # Fail-open: this is a supplemental check on top of JWT auth, not the
        # primary access gate. A transient DB hiccup must not lock everyone out.
        logger.warning("_is_device_revoked check failed for %s/%s: %s — allowing request", device_id, user_id, exc)
        revoked = False
        ttl = _DEVICE_FAILED_LOOKUP_TTL

    with _device_cache_lock:
        # A lookup that began before a disconnect must not store its stale answer after it.
        if gen == _device_cache_gen:
            _device_revoked_cache[cache_key] = (revoked, time.monotonic(), ttl)
    return revoked


def invalidate_device_cache(device_id: str, user_id: str) -> None:
    """Call immediately after revoking (or re-registering) a session so the change takes effect on this worker without waiting for the TTL."""
    global _device_cache_gen
    with _device_cache_lock:
        _device_revoked_cache.pop((device_id, user_id), None)
        _device_cache_gen += 1


def clear_device_cache() -> None:
    """For bulk revocations (sessions auto-disconnect) — drops every cached answer."""
    global _device_cache_gen
    with _device_cache_lock:
        _device_revoked_cache.clear()
        _device_cache_gen += 1


# ---------------------------------------------------------------------------
# Trusted-device cache — the "remember this device for 30 days" MFA bypass.
# Unlike _is_device_revoked above, this check is the security boundary itself
# (whether an AAL1 token is allowed through for a user who has MFA enabled),
# so it is FAIL-CLOSED: any lookup failure rejects the request rather than
# allowing it, and the short TTL just avoids a DB round-trip on every request.
# ---------------------------------------------------------------------------
_trusted_device_cache: dict = {}
_TRUSTED_DEVICE_TTL = 5  # seconds


def _hash_device_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _is_device_trusted(token: str, user_id: str) -> bool:
    token_hash = _hash_device_token(token)
    cache_key = (token_hash, user_id)
    now = time.monotonic()
    cached = _trusted_device_cache.get(cache_key)
    if cached and (now - cached[1]) < _TRUSTED_DEVICE_TTL:
        return cached[0]

    trusted = False
    for attempt in range(2):
        try:
            db = get_admin_client()
            res = (
                db.table("trusted_devices")
                .select("expires_at")
                .eq("token_hash", token_hash)
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
            rows = res.data or []
            if rows:
                import datetime as _dt
                expires_at = _dt.datetime.fromisoformat(rows[0]["expires_at"].replace("Z", "+00:00"))
                trusted = expires_at > _dt.datetime.now(_dt.timezone.utc)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("_is_device_trusted attempt 1 failed for user %s: %s — resetting and retrying", user_id, exc)
                reset_admin_client()
                time.sleep(0.05)
            else:
                logger.warning("_is_device_trusted failed after 2 attempts for user %s: %s — rejecting (fail-closed)", user_id, exc)
                trusted = False

    _trusted_device_cache[cache_key] = (trusted, now)
    return trusted


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

def _decode_token(token: str) -> dict:
    import datetime as _dt
    public_key = _get_public_key()
    supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    return jwt.decode(
        token,
        public_key,
        algorithms=["ES256"],
        audience="authenticated",
        issuer=f"{supabase_url}/auth/v1",
        leeway=_dt.timedelta(seconds=60),
    )


# ---------------------------------------------------------------------------
# Superadmin support mode (see support_mode.py)
# ---------------------------------------------------------------------------
_org_exists_cache: dict = {}  # org_id -> (name or None, monotonic time)
_ORG_EXISTS_TTL = 300


def support_org_name(org_id: str) -> str | None:
    """The org's name, or None when there is no such org (cached 5 min)."""
    now = time.monotonic()
    cached = _org_exists_cache.get(org_id)
    if cached and (now - cached[1]) < _ORG_EXISTS_TTL:
        return cached[0]
    db = get_admin_client()
    rows = db.table("organizations").select("id, name").eq("id", org_id).execute().data or []
    name = (rows[0].get("name") or "") if rows else None
    _org_exists_cache[org_id] = (name, now)
    return name


def verify_support_request(authorization: str | None, org_id: str) -> str | None:
    """The superadmin's user id when the request may act inside `org_id`, else None.
    Decided from the token + the DB profile only — never from anything else the browser sends."""
    try:
        uuid.UUID(org_id)
    except (ValueError, TypeError, AttributeError):
        return None
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        user_id = _decode_token(authorization[7:].strip()).get("sub")
    except Exception:
        return None
    if not user_id or not _get_profile(user_id).get("is_superadmin"):
        return None
    try:
        if support_org_name(org_id) is None:
            return None
    except Exception as exc:
        logger.warning("support mode: org lookup failed for %s: %s", org_id, exc)
        return None
    return user_id


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(_security)],
) -> dict:
    token = credentials.credentials

    try:
        payload = _decode_token(token)
        user_id = payload.get("sub")
        email = payload.get("email", "")
        aal = payload.get("aal")
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid token")
    except jwt.ExpiredSignatureError:
        logger.warning("JWT rejected — expired")
        raise HTTPException(status_code=401, detail="Token expired")
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("JWT rejected — invalid (%s): %s", type(exc).__name__, exc)
        raise HTTPException(status_code=401, detail="Invalid token")

    device_id = request.headers.get("X-Device-Id")
    if device_id and _is_device_revoked(device_id, user_id):
        raise HTTPException(status_code=401, detail="device_revoked")

    profile = _get_profile(user_id)
    # Who made this request, for a crash report of it (main.global_exception_handler → error_reports).
    _support = support_mode.current()
    request.state.error_user = {"id": user_id, "org_id": _support["org_id"] if _support else profile.get("org_id")}

    if profile.get("mfa_enabled") and aal != "aal2":
        trusted_token = request.headers.get("X-Trusted-Device-Token")
        if not trusted_token or not _is_device_trusted(trusted_token, user_id):
            raise HTTPException(status_code=401, detail="mfa_challenge_required")

    support = support_mode.current()
    if request.headers.get(support_mode.HEADER) and not (support and support["user_id"] == user_id):
        # The middleware verifies the header first; reaching here without its mark means it refused.
        raise HTTPException(status_code=403, detail="אין הרשאה")
    if support:
        return {
            "id": user_id,
            "email": "",
            "role": "owner",
            "full_name": support_mode.SYSTEM_NAME,
            "gender": None,
            "birth_date": None,
            "avatar_storage_key": None,
            "org_id": support["org_id"],
            "status": "active",
            "is_superadmin": True,
            "onboarding_dismissed": profile["onboarding_dismissed"],
            "notification_preferences": profile["notification_preferences"],
            "work_phone": None,
            "mfa_enabled": profile.get("mfa_enabled", False),
            "control_domains": [],
            "control_domain_levels": {},
            "support_mode": True,
        }

    return {
        "id": user_id,
        "email": email,
        "role": profile["role"],
        "full_name": profile["full_name"],
        "gender": profile.get("gender"),
        "birth_date": profile.get("birth_date"),
        "avatar_storage_key": profile.get("avatar_storage_key"),
        "org_id": profile["org_id"],
        "status": profile.get("status", "active"),
        "is_superadmin": profile["is_superadmin"],
        "onboarding_dismissed": profile["onboarding_dismissed"],
        "notification_preferences": profile["notification_preferences"],
        "work_phone": profile.get("work_phone"),
        "mfa_enabled": profile.get("mfa_enabled", False),
        "control_domains": profile.get("control_domains") or [],
        "control_domain_levels": profile.get("control_domain_levels") or {},
    }
