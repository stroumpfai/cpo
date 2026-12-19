import logging
import os
import time
from datetime import datetime, timezone

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import login_guard
from config import COOKIE_SECURE, JWT_EXPIRY_DAYS
from error_codes import AppError
from models import LoginRequest, LoginResponse
from security import AUTH_COOKIE_NAME, create_token, revoke_token
import storage
from storage import load_config
from utils import hash_password, needs_rehash, verify_password

router = APIRouter(tags=["auth"])

logger = logging.getLogger("uvicorn.error")

_bearer_optional = HTTPBearer(auto_error=False)

_DUMMY_HASH_CACHE: str | None = None


def _dummy_hash() -> str:
    global _DUMMY_HASH_CACHE
    if _DUMMY_HASH_CACHE is None:
        _DUMMY_HASH_CACHE = hash_password("__dummy_timing__")
    return _DUMMY_HASH_CACHE

# Overridable for automated e2e runs, where every login comes from 127.0.0.1
# and a full suite exceeds the human-scale default within one window.
_LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "5"))
_LOGIN_WINDOW_SECONDS = 60

# {ip: [monotonic timestamps of recent attempts]}
# In-process only — assumes a single uvicorn process (see the Dockerfile CMD
# comment); multiple workers/replicas would each keep their own store.
_login_attempts: dict[str, list[float]] = {}


def clear_login_attempts() -> None:
    """Reset the in-process login limits, per IP and per account (for tests)."""
    _login_attempts.clear()
    login_guard.reset()


def _check_login_rate_limit(ip: str) -> None:
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    # Evict IPs whose window has expired to prevent unbounded growth
    stale = [i for i, ts in _login_attempts.items() if not ts or ts[-1] <= cutoff]
    for i in stale:
        del _login_attempts[i]
    recent = [t for t in _login_attempts.get(ip, []) if t > cutoff]
    if len(recent) >= _LOGIN_MAX_ATTEMPTS:
        raise AppError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="too_many_logins",
            message="Too many login attempts",
        )
    _login_attempts[ip] = recent + [now]


def _set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=JWT_EXPIRY_DAYS * 86400,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    # Every attempt leaves one log line, successful or not. %r keeps a
    # username with line breaks in it from forging further lines.
    try:
        _check_login_rate_limit(ip)
        # Per account, whatever address the attempts come from — see login_guard.
        login_guard.check(body.username)
    except AppError:
        logger.warning("Login blocked (too many attempts): username=%r ip=%s", body.username, ip)
        raise
    try:
        cfg = load_config()
    except FileNotFoundError:
        # A database with no admin account: nobody can sign in until one is
        # created with scripts/create_admin.py. Say so instead of a bare 500.
        raise AppError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="not_initialized",
            message="The application is not set up yet: no administrator account exists",
        ) from None

    # Admins take precedence over CPOs on username collision (creation rejects
    # cross-role duplicates). A single verify_password call always runs to
    # equalise timing (prevents username enumeration).
    admin = next((a for a in cfg.admins if a.username == body.username), None)
    cpo = None if admin else next((c for c in cfg.cpos if c.username == body.username), None)
    account = admin or cpo
    hash_to_check = account.password_hash if account else _dummy_hash()
    if not verify_password(body.password, hash_to_check) or account is None:
        login_guard.record_failure(body.username)
        logger.warning("Login failed (invalid credentials): username=%r ip=%s", body.username, ip)
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="invalid_credentials",
            message="Invalid credentials",
        )
    login_guard.clear(body.username)

    # The only moment the plain password is at hand: move a legacy bcrypt hash
    # (or one with outdated parameters) to the current Argon2id settings.
    if needs_rehash(account.password_hash):
        storage.upgrade_password_hash(
            "admin" if admin is not None else "cpo",
            account.id,
            hash_password(body.password),
            expected_hash=account.password_hash,
        )

    role = "admin" if admin is not None else "cpo"
    storage.record_login(role, account.id, datetime.now(tz=timezone.utc).isoformat())
    logger.info("Login succeeded: role=%s username=%r ip=%s", role, body.username, ip)

    if admin is not None:
        token = create_token(user_id=str(admin.id), role="admin", version=admin.token_version)
        _set_auth_cookie(response, token)
        return LoginResponse(role="admin")

    token = create_token(user_id=cpo.id, role="cpo", version=cpo.token_version)
    _set_auth_cookie(response, token)
    return LoginResponse(role="cpo")


@router.post("/logout")
def logout(
    response: Response,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_optional)] = None,
    cpo_token: Annotated[str | None, Cookie(alias=AUTH_COOKIE_NAME)] = None,
):
    # Revoke the token on the server, then clear the cookie. Without the
    # first step a copy of the token would keep working until it expires.
    revoke_token(creds.credentials if creds else cpo_token)
    response.delete_cookie(AUTH_COOKIE_NAME, path="/", httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return {"message": "Logged out"}
