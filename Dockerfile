# ── Stage 1: install the Python packages ────────────────────────────────────
# Alpine (musl) throughout. --only-binary makes a package without a ready-made
# musllinux wheel fail the build with a clear message, instead of attempting a
# source build that would need gcc and Rust in this stage.
FROM python:3.14-alpine AS builder

WORKDIR /build
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --only-binary :all: -r requirements.txt

# ── Stage 2: runtime image ───────────────────────────────────────────────────
FROM python:3.14-alpine

# Version baked in at build time, shown in the UI (CPO sidebar, admin header):
#   docker build --build-arg APP_VERSION=1.5.0 \
#                --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) ...
# APP_VERSION is used verbatim — deliberately one value rather than the major
# and build parts it used to be assembled from, because concatenating them
# silently mangled any full version string put in either half.
# Both can also be overridden at runtime (e.g. CPO_VERSION in .env), which
# takes precedence over what is baked in here and needs no rebuild.
ARG APP_VERSION=dev
ARG GIT_COMMIT=unknown

ENV CPO_VERSION="${APP_VERSION}" \
    CPO_COMMIT="${GIT_COMMIT}"

WORKDIR /app

# Copy installed packages and console-scripts from the build stage.
COPY --from=builder /usr/local/lib/python3.14/site-packages \
                    /usr/local/lib/python3.14/site-packages
COPY --from=builder /usr/local/bin/uvicorn /usr/local/bin/uvicorn

# Copy backend source (includes pre-built frontend in dist/ after `npm run build`)
COPY backend/ ./

# Runtime preparation, as root:
# - apk upgrade: the published base image can lag behind Alpine's security
#   fixes; this picks them up at build time.
# - drop pip: nothing is installed at runtime, and the packages pip bundles
#   would otherwise show up in the image's vulnerability scan.
# - clear any setuid/setgid bit (Alpine ships none today): the app runs no
#   such program, and without the bit a flaw in one cannot be used to become
#   root from inside the container.
# - create the volume mount-points and the unprivileged user. uid 1000 is
#   fixed because existing data folders on the host are owned by it.
RUN apk upgrade --no-cache \
    && python -m pip uninstall -y pip \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
    && mkdir -p /app/config /app/data \
    && adduser -D -u 1000 appuser \
    && chown -R appuser /app/config /app/data

# Default user. Any other non-root uid works too (`--user`, or CPO_UID with
# docker compose) as long as it owns the mounted config and data folders:
# nothing inside the image has to be writable.
USER appuser

EXPOSE 8002

# Single process only: login/order rate limiting and SSE tokens (security.py,
# routers/auth.py, services/order_service.py) are per-process in-memory state
# with no shared backing store. Adding --workers (or running multiple
# replicas without a shared store, e.g. Redis) would split that state across
# processes and silently defeat the rate limits.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002"]
