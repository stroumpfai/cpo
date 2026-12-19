import secrets
import string
import uuid
from datetime import date, datetime, timedelta, timezone

import bcrypt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from config import (
    ARGON2_MEMORY_KIB,
    ARGON2_PARALLELISM,
    ARGON2_TIME_COST,
    GRACE_PERIOD_MINUTES,
    MIN_LINK_LENGTH,
)

_hasher = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_KIB,
    parallelism=ARGON2_PARALLELISM,
)


def new_id() -> str:
    return str(uuid.uuid4())


def generate_link(length: int = MIN_LINK_LENGTH) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def hash_password(plain: str) -> str:
    """Argon2id, with the parameters from config."""
    return _hasher.hash(plain)


def _is_bcrypt(hashed: str) -> bool:
    return hashed.startswith("$2")


def verify_password(plain: str, hashed: str) -> bool:
    """Check a password against a stored hash, Argon2id or legacy bcrypt.

    Anything that is neither, or that the library cannot parse, is a mismatch.
    """
    if _is_bcrypt(hashed):
        # Hashes from before the move to Argon2id. bcrypt only accounts for
        # the first 72 bytes and bcrypt 5 raises on more, so clamp as the old
        # hash_password did.
        try:
            return bcrypt.checkpw(plain.encode()[:72], hashed.encode())
        except ValueError:
            return False
    try:
        return _hasher.verify(hashed, plain)
    except (Argon2Error, InvalidHashError):
        return False


def needs_rehash(hashed: str) -> bool:
    """True for a legacy bcrypt hash or an Argon2 one with outdated parameters."""
    if _is_bcrypt(hashed):
        return True
    try:
        return _hasher.check_needs_rehash(hashed)
    except (Argon2Error, InvalidHashError):
        return False


def now_utc() -> datetime:
    # Session times are stored in UTC; always compare against UTC.
    # replace(tzinfo=None) strips awareness so it compares with naive session_datetime() results.
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


def session_datetime(session_date: date, hhmm: str) -> datetime:
    """Combine a date and an 'HH:MM' string into a naive UTC datetime."""
    h, m = map(int, hhmm.split(":"))
    return datetime(session_date.year, session_date.month, session_date.day, h, m)


def compute_session_status(
    session_date: date,
    start_time: str,
    end_time: str,
    grace_period_minutes: int = GRACE_PERIOD_MINUTES,
    closed_at=None,
) -> str:
    if closed_at is not None:
        return "closed"

    now = now_utc()
    start_dt = session_datetime(session_date, start_time)
    end_dt = session_datetime(session_date, end_time)
    close_dt = end_dt + timedelta(minutes=grace_period_minutes)

    if now < start_dt:
        return "upcoming"
    if now <= close_dt:
        return "active"
    return "closed"
