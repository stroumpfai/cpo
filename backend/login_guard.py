"""
Per-account limit on failed password checks.

The per-IP login limit (routers/auth.py) stops one client hammering the login
form, but an attacker spread over many addresses gets five tries a minute from
each of them. This counts failures per username instead, whatever address they
come from, and refuses further password checks for that account once the limit
is reached — until the oldest failure leaves the window.

It guards every place a password is checked against an account: login, the two
change-password endpoints, and the "enter your own password" confirmation on
teammate removal and peer reset. Otherwise a stolen session could guess the
password there without ever touching the login form.

Trade-off, accepted: someone who knows a username can lock that account out
for up to a window by failing on purpose. The lock lifts by itself, and an
admin (or a teammate) resetting the password lifts it at once.

In-process only, like the IP limit — assumes a single uvicorn process.
"""
import os
import time

from fastapi import status

from error_codes import AppError

# Overridable for automated e2e runs — see LOGIN_MAX_ATTEMPTS.
MAX_FAILURES = int(os.getenv("LOGIN_MAX_FAILURES", "10"))
WINDOW_SECONDS = 15 * 60

# {lower-cased username: [monotonic timestamps of recent failures]}
_failures: dict[str, list[float]] = {}


def _key(username: str) -> str:
    return username.strip().lower()


def _recent(key: str, now: float) -> list[float]:
    cutoff = now - WINDOW_SECONDS
    return [t for t in _failures.get(key, []) if t > cutoff]


def check(username: str) -> None:
    """Raise 429 if this account has used up its failed attempts.

    Same code and message as the per-IP limit, and unknown usernames are
    counted like real ones, so the response does not reveal whether an
    account exists.
    """
    if len(_recent(_key(username), time.monotonic())) >= MAX_FAILURES:
        raise AppError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="too_many_logins",
            message="Too many login attempts",
        )


def record_failure(username: str) -> None:
    now = time.monotonic()
    cutoff = now - WINDOW_SECONDS
    # Evict accounts whose window has expired to prevent unbounded growth
    for stale in [k for k, ts in _failures.items() if not ts or ts[-1] <= cutoff]:
        del _failures[stale]
    key = _key(username)
    _failures[key] = _recent(key, now) + [now]


def clear(username: str) -> None:
    """Forget an account's failures — after a successful check or a reset."""
    _failures.pop(_key(username), None)


def reset() -> None:
    """Forget everything (for tests)."""
    _failures.clear()
