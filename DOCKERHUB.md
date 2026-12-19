# CPO — Chief Pizza Officer

A lightweight, self-hosted web app for coordinating team pizza orders.

A **Chief Pizza Officer** opens a time-bound ordering session; team members visit a shareable link — no account, no login — and pick their pizzas; the CPO watches a live order board and exports the consolidated list for the pizzeria.

One container, one SQLite file, no external services. Backend (FastAPI) serves the bundled React SPA.

- **Source:** https://github.com/stroumpfai/cpo
- **License:** MIT

---

## Tags

| Tag | Contents |
|---|---|
| `1.7.0` | Current release |
| `latest` | Same as the newest version tag |

The running version is shown in the CPO sidebar and the admin header, logged at startup (`INFO: CPO 1.7.0 — 368fdc4`), and served at `GET /api/version` (requires a signed-in user).

---

## Quick start

```bash
mkdir -p ./data
# The container runs as UID 1000 — give that UID write access to the bind mount.
sudo chown -R 1000:1000 ./data

docker run -d --name cpo \
  -p 8002:8002 \
  -v "$PWD/data:/app/data" \
  -e JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  -e COOKIE_SECURE=false \
  crocblanc/cpo:1.7.0
```

`JWT_SECRET` is mandatory and must be at least 32 characters — the app refuses to start without it, or with a shorter one, by design. Keep the same value across restarts or every session token is invalidated.

`COOKIE_SECURE=false` is only for plain-HTTP local runs. Behind TLS, drop it (see [Behind a reverse proxy](#behind-a-reverse-proxy)).

### docker-compose.yml

```yaml
services:
  app:
    image: crocblanc/cpo:1.7.0
    ports:
      - "8002:8002"
    volumes:
      - ./data:/app/data
    environment:
      JWT_SECRET: "<64 random hex characters — see the command above>"
      # TRUSTED_PROXY: 172.18.0.2
    restart: unless-stopped
```

---

## Create the first admin

A fresh database has no accounts, and there is no self-signup for admins. Create the first one from inside the running container:

```bash
docker exec -it cpo python -c "
from datetime import datetime, timezone
from getpass import getpass
import storage, utils
storage.insert_admin('admin', utils.hash_password(getpass('Password: ')),
                     datetime.now(timezone.utc).isoformat())
print('admin created')
"
```

The prompt keeps the password out of your shell history. Then open `http://localhost:8002/login` and sign in.

Password rules are enforced everywhere passwords are *changed* in the app (min 8 characters, not in the OWASP 10k worst-passwords list, must not contain the username or words like `pizza`/`cpo`). This bootstrap command bypasses them, so choose a strong password yourself.

---

## First run, end to end

1. **Sign in as admin** → `/admin`.
2. **Create a team** and its first CPO login (team name, username, e-mail, initial password). You deliver that password yourself — the app sends no e-mail, ever.
3. **Sign in as the CPO** → `/dashboard`.
4. **Create a menu** (`Menus`) with pizza names and prices. One menu is the default; JSON import/export is available.
5. **Open a session** (`New session`): date, start time, end time, grace period.
6. **Share the team's ordering link** (`/orders/{link}`) — a 16+ character random link, unique per team. Members enter a name or e-mail address, add pizzas to a cart and submit. No account needed.
7. **Watch the board** — the dashboard updates live over Server-Sent Events, with a per-person view and an anonymised consolidated view to send to the pizzeria.

**Adding a second CPO** (a deputy covering holidays): any CPO generates a single-use invite link under `Team` and shares it. The invitee opens `/join/{token}`, picks their own username and password, and lands signed in. Links expire after 24 hours and can be revoked. All CPO logins on a team are equal peers.

---

## Configuration

Everything is an environment variable.

| Variable | Required | Default | Description |
|---|---|---|---|
| `JWT_SECRET` | **yes** | — | HS256 signing key, at least 32 characters. No fallback: the app will not start without it |
| `TRUSTED_PROXY` | behind a proxy: **yes** | — | Comma-separated proxy IPs/CIDRs. Enables `X-Forwarded-For` parsing |
| `COOKIE_SECURE` | no | `true` | `Secure` flag on the auth cookie. `false` only for plain HTTP |
| `ALLOWED_ORIGINS` | no | same-origin | Comma-separated CORS origins, e.g. `https://cpo.example.com` |
| `DATABASE_PATH` | no | `/app/data/cpo.db` | SQLite database file |
| `DATA_DIR` | no | `/app/data` | Data directory holding the database |
| `CONFIG_PATH` | no | `/app/config/config.json` | Legacy JSON credentials — read once, for the JSON→SQLite import |
| `CPO_VERSION` | no | baked in at build | Overrides the displayed version at runtime (applies on restart) |
| `CPO_COMMIT` | no | baked in at build | Overrides the displayed commit |
| `DEBUG` | no | `false` | `true` exposes the OpenAPI schema and `/docs` + `/redoc`. Leave off in production |

Generate a secret with:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

> Set `CPO_VERSION`/`CPO_COMMIT` only if you actually want to override them — an empty value is passed straight through and blanks the version display instead of falling back to the baked-in one.

---

## Behind a reverse proxy

```
TRUSTED_PROXY=172.18.0.2
ALLOWED_ORIGINS=https://cpo.example.com
# COOKIE_SECURE defaults to true — leave it
```

**Set `TRUSTED_PROXY`.** Without it, every request appears to come from the proxy's IP. Two things break: the order rate limit (1 submission per IP per 5 s) becomes global, so one person can block the whole team, and the client IP shown next to each order — the CPO's tool for spotting coordinated spam — is useless. The app logs a warning at startup when it is unset.

The container speaks plain HTTP on 8002; terminate TLS at the proxy. Server-Sent Events power the live board, so disable response buffering for `/api/cpo/sessions/*/summary/sse` (nginx: `proxy_buffering off;`).

---

## Run one instance only

Do not add `--workers`, and do not scale this service to multiple replicas.

Login throttling, order rate limiting and SSE tokens are per-process in-memory state with no shared backing store. A second process silently halves the effective rate limits and breaks token handoff. The image's `CMD` is deliberately a single uvicorn process.

---

## Data and backup

Everything lives in one bind-mounted directory:

```
/app/data/
├── cpo.db                   # accounts, teams, menus, sessions, orders
├── cpo.db-wal, cpo.db-shm   # SQLite write-ahead-log sidecars
└── _migrated_json/          # archived legacy JSON files, if any were imported
```

The database runs in WAL mode, so back up all three `cpo.db*` files together, or take a consistent snapshot:

```bash
docker exec cpo python -c "
import sqlite3
sqlite3.connect('/app/data/cpo.db').backup(sqlite3.connect('/app/data/backup.db'))
"
```

`/app/config` is only needed if you are migrating an old JSON-file install; otherwise leave it unmounted.

---

## Upgrading

```bash
docker compose pull && docker compose up -d
```

Schema migrations (Alembic) run automatically at startup and are logged. Back up `/app/data` first — there is no automated downgrade path.

Coming from a pre-SQLite JSON install? Mount your old `config.json` at `/app/config` and the `data/{cpo_id}/*.json` tree at `/app/data`. On first start the app imports both in a single transaction and archives the originals (`data/_migrated_json/`, `config.json.migrated`). Any error rolls the import back and aborts startup, so it never boots with partial data.

---

## Health check

`GET /api/health` needs no authentication and returns `{"status":"ok"}`.

```yaml
healthcheck:
  test: ["CMD", "python", "-c",
         "import urllib.request; urllib.request.urlopen('http://localhost:8002/api/health')"]
  interval: 30s
  timeout: 5s
  retries: 3
```

---

## Image details

| | |
|---|---|
| Base | `python:3.14-slim` (Python 3.14.7) |
| Exposed port | `8002` |
| Runs as | `appuser`, UID/GID 1000 (non-root) |
| Volumes | `/app/data` (required), `/app/config` (legacy imports only) |
| Process | one uvicorn worker — see [Run one instance only](#run-one-instance-only) |

Security defaults: Argon2id password hashing (19 MiB, 2 iterations), JWT auth (HS256, 14-day expiry) in an `HttpOnly` cookie, a strict Content-Security-Policy, a 1 MB request body cap, and rate limiting on both login and order submission.

---

## Languages

The UI ships in English, Swiss German, Swiss French and Swiss Italian. The public ordering page follows the visitor's browser and offers a switcher; admins and CPOs pin a language to their own account. Nothing to configure.
