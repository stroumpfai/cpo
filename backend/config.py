import os

# File paths (overridable via environment for local dev)
# CONFIG_PATH and DATA_DIR now only locate legacy JSON data for the one-time
# import into SQLite; all live data is in the database at DATABASE_PATH.
CONFIG_PATH = os.getenv("CONFIG_PATH", "/app/config/config.json")
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
DATABASE_PATH = os.getenv("DATABASE_PATH", os.path.join(DATA_DIR, "cpo.db"))

# JWT
_jwt_secret = os.getenv("JWT_SECRET")
if not _jwt_secret:
    raise RuntimeError(
        "JWT_SECRET environment variable is not set. "
        "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
    )
# HS256 is only as strong as its key: a short or well-known secret can be
# guessed offline from any one token, and then every token can be forged.
JWT_SECRET_MIN_LENGTH = 32
if len(_jwt_secret) < JWT_SECRET_MIN_LENGTH or "change-me" in _jwt_secret.lower():
    raise RuntimeError(
        f"JWT_SECRET is too weak: it must be at least {JWT_SECRET_MIN_LENGTH} "
        "characters and not the placeholder from the documentation. "
        "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
    )
JWT_SECRET: str = _jwt_secret
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_DAYS = 14

# Session rules
GRACE_PERIOD_MINUTES = 2
RATE_LIMIT_SECONDS = 5

# Upper bound on the orders one session accepts. Far above any real team
# lunch; it only stops a leaked link from filling the database.
MAX_ORDERS_PER_SESSION = int(os.getenv("MAX_ORDERS_PER_SESSION", "1000"))

# Team invite links expire after this long if unused
TEAM_INVITE_EXPIRY_HOURS = 24

# Live dashboard streams one login may hold open at once (a few tabs or
# devices). Each stream reads the database every second.
SSE_MAX_STREAMS_PER_LOGIN = 5
# How often an open stream re-checks that its login still exists and has not
# been signed out (logout, password change, removal from the team).
SSE_RECHECK_SECONDS = 15

# Data retention. The client IP of an order only serves to spot spam while
# its session runs, so it is blanked this many days after the session ended
# (0 = keep it). How long the sessions themselves are kept is each team's own
# setting (teams.retention_days), not a deployment-wide one.
IP_RETENTION_DAYS = int(os.getenv("IP_RETENTION_DAYS", "7"))
# How often the retention job runs (it also runs once at startup).
RETENTION_INTERVAL_SECONDS = 3600

# Security
# Argon2id, OWASP baseline. Memory is per hash in progress: login runs in the
# thread pool, so the worst case is (pool size x ARGON2_MEMORY_KIB).
# Raising any of these upgrades each stored hash at its owner's next login.
ARGON2_TIME_COST = 2
ARGON2_MEMORY_KIB = 19456   # 19 MiB
ARGON2_PARALLELISM = 1
MIN_LINK_LENGTH = 16

# Maximum accepted request body size (menu imports are the largest legitimate payload)
MAX_BODY_BYTES = 1_000_000

# Auth cookie: Secure flag should stay on in production (TLS-terminating proxy);
# set COOKIE_SECURE=false only for plain-HTTP local runs.
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"
