# CPO — Chief Pizza Officer

A lightweight, self-hosted web app for coordinating team pizza orders. A **Chief Pizza Officer** opens a time-bound ordering session; team members visit a shareable link (no login required) to pick their pizzas; the CPO watches a live order summary and exports the consolidated list for the pizzeria.

## Features

- **Role-based access** — Admin manages teams; CPOs run their team; team members order without an account
- **Several CPOs per team** — a team can have more than one login (e.g. a deputy covering holidays), all equal peers; new ones join through a single-use invite link
- **Time-bound sessions** — Sessions open and close automatically at configured times, with an optional grace period
- **Live order board** — CPO dashboard updates in real time via Server-Sent Events
- **Per-team menus** — CPOs curate named pizza lists (name + price) that persist across sessions; one is the default
- **Menu import / export** — Share or back up menus as JSON
- **Four languages** — English, Swiss German, Swiss French and Swiss Italian; the ordering page follows the visitor's browser (with a switcher), CPOs and admins pin a language to their account
- **Single-file database** — All data in one SQLite file on a mounted Docker volume; existing JSON-file installs are imported automatically on first start
- **Single container** — Backend (FastAPI) serves the bundled React SPA; one `docker compose up` is all it takes

## Roles

| Role | Access | Can do |
|---|---|---|
| **Admin** | `/admin` (login required) | Create and manage teams and their CPO logins, and other admins |
| **CPO** | `/dashboard` (login required) | Manage sessions, menus, live order board, and their team's other CPO logins |
| **Team member** | `/orders/{link}` (no login) | Submit orders while session is active |
| *(invitee)* | `/join/{token}` (no login) | Redeem an invite link to create a CPO login on an existing team |

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.14 · FastAPI · uvicorn |
| Frontend | React 19 · React Router 7 · Vite |
| Auth | JWT (HS256, 14-day expiry) |
| Storage | SQLite (SQLAlchemy Core + Alembic migrations) |
| Real-time | Server-Sent Events (SSE) |
| Container | Docker (single image) |

---

## Quick Start (Docker)

### 1. Build the frontend and the image

```bash
cd frontend && npm install && npm run build && cd ..
docker build --build-arg APP_VERSION=1.5.0 \
             --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) -t cpo-app .
```

`APP_VERSION` and `GIT_COMMIT` stamp the version shown in the app, so you can
tell which build an instance is running. Both are optional and both are read
from `.env` when you use `docker compose build` — see
[Version stamping](#version-stamping).

### 2. Create local data directories and configure

```bash
mkdir -p ./config ./data
# The container runs as UID 1000 unless CPO_UID says otherwise. Give that UID write access to the bind-mounted dirs.
sudo chown -R 1000:1000 ./config ./data
cp .env.example .env
```

> **Note:** If your host user is already UID 1000 (check with `id -u`) the `chown` is a no-op and can be skipped. To run as a different user instead of changing the folders' owner, set `CPO_UID` (and `CPO_GID` if it differs) in `.env` to the owner of the two folders — any non-root id works.

Edit `.env` and set a strong `JWT_SECRET`:

```
JWT_SECRET=<paste the output of the command below>
```

See [Configuration](#configuration) for all options.

### 3. Run

```bash
docker compose up -d
```

On a fresh install, create the admin account first (writes directly into the database file):

```bash
venv/bin/python scripts/create_admin.py --db ./data/cpo.db
```

Then open `http://localhost:8002/login` and sign in as admin.

**Upgrading from a JSON-file install?** Nothing to do: on first start the app runs its schema migrations, imports `config.json` and all `data/{cpo_id}/*.json` files into `data/cpo.db`, and archives the originals (`data/_migrated_json/`, `config.json.migrated`). Check the logs:

```bash
docker compose logs app | grep -i "import"
```

---

## Development Setup

### Backend (FastAPI)

```bash
cd backend
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt   # runtime + test tools; the image installs requirements.txt only

# Run with hot-reload
uvicorn main:app --reload --host 0.0.0.0 --port 8002
```

### Frontend (React + Vite)

In a second terminal:

```bash
cd frontend
npm install
npm run dev          # dev server on http://localhost:5173 (proxies /api → :8002)
```

The Vite dev server proxies `/api` requests to `localhost:8002`, so the frontend and backend talk without CORS issues.

### Production build (frontend bundled into backend)

```bash
cd frontend && npm run build    # outputs to backend/dist/
```

FastAPI then serves `backend/dist/` as a static SPA for all non-`/api` paths.

---

## Internationalization

The UI ships in four languages: `en` (default and fallback), `de-CH`, `fr-CH`
and `it-CH`. English is the source of truth — every other file is a translation
of it.

Which language a visitor gets, first hit wins:

1. the `cpo_lang` entry in `localStorage` (written by the switcher on the public
   pages, and mirrored from the account preference after login);
2. the `language` on the logged-in account (`GET /api/cpo/me` or
   `GET /api/admin/me`; `NULL` means "no opinion, follow the browser");
3. `navigator.languages` — exact tag first, then the primary subtag, so a
   browser set to `de`, `de-DE` or `de-AT` lands on `de-CH`;
4. `en`.

CPOs pick their language in **Settings → Your preferences**, admins in the
Admin panel's **My account** card. Both persist server-side, so the choice
follows the account to any browser, and neither logs you out.

Swiss conventions apply: `de-CH` never uses `ß` (always `ss`), dates render as
`01.08.2026`, prices stay `12.50` everywhere.

### Adding a language

Everything a new language needs is one JSON file and one registry row:

1. **Copy the English file**:
   `cp frontend/src/i18n/locales/en.json frontend/src/i18n/locales/rm-CH.json`
   and translate **every value**. Keep the keys, the `{{placeholders}}` and the
   `_one` / `_other` plural suffixes exactly as they are.
2. **Register it** — one row in `frontend/src/i18n/locales.js`, the only
   extension point:
   ```js
   import rmCH from './locales/rm-CH.json';
   export const LOCALES = [
     …,
     { tag: 'rm-CH', label: 'Rumantsch', resource: rmCH },
   ];
   ```
   The switcher, the Settings dropdown and i18next's `supportedLngs` are all
   derived from this list.
3. **Allow the tag server-side** — extend the `Language` literal in
   `backend/models.py`:
   ```python
   Language = Literal["en", "de-CH", "fr-CH", "it-CH", "rm-CH"]
   ```
   Without this, `PATCH /api/cpo/language` rejects the new tag with a 422 and
   the preference cannot be saved. No migration is needed — the column is plain
   text.
4. **Run `cd frontend && npm test`**. The parity test
   (`src/test/i18n/parity.test.js`) compares each locale against `en` and names
   every missing key, every empty value and every mismatched `{{placeholder}}`;
   it also fails on any `ß` in `de-CH`. A backend test checks the other seam:
   every error code in `backend/error_codes.py` must have an `errors.<code>`
   entry in `en.json`.

Fluency is not something a test can check — have a native speaker read the file
before shipping it.

---

## Running Tests

```bash
# Backend
cd backend && pytest tests/ -v

# Frontend (unit)
cd frontend && npm test

# Frontend (E2E — starts its own backend)
cd frontend && E2E_PORT=8123 npx playwright test
```

The E2E suite starts a throwaway backend on `E2E_PORT` (default 8002) against a
temporary data directory, and wipes that database between tests. Point it at a
**free** port: `reuseExistingServer` is on outside CI, so if something is already
listening there — a dev server, a running container — the suite silently tests
that instance and deletes its data. It also needs `config/test-config.json`
(gitignored) holding the admin account the fixtures seed; copy
`config/config.example.json` and replace its placeholder `password_hash` with a bcrypt
hash of the admin password in `e2e/fixtures.js` (the placeholders are refused on import).

Test coverage includes:
- **Unit**: Pydantic models, storage I/O, session status computation, password hashing
- **Integration**: auth (login, JWT, role guards), admin endpoints, CPO endpoints (sessions, menus, summaries, order deletion), public order endpoints, SSE streaming
- **End-to-end**: full ordering flow, grace-period logic, rate limiting, role separation, multi-pizza submissions, a German ordering run and the account language surviving a login from a clean browser
- **Translations**: key parity against `en`, placeholder consistency, and every backend error code having a message

---

## Configuration

### Environment variables

All configuration is via environment variables (`.env` file or passed directly to the container):

| Variable | Required | Default | Description |
|---|---|---|---|
| `JWT_SECRET` | **yes** | — (no default) | HS256 signing key, at least 32 characters. There is deliberately no fallback: the app refuses to start without it, with a shorter one, or with the `change-me…` placeholder |
| `ALLOWED_ORIGINS` | no | same-origin | Comma-separated CORS origins (e.g. `https://cpo.example.com`) |
| `TRUSTED_PROXY` | behind a proxy: **yes** | — | Comma-separated IPs of reverse proxies (enables `X-Forwarded-For` parsing). Without it, all requests appear to come from the proxy IP: rate limits become global (one user can block everyone) and per-order IP tracking is useless |
| `COOKIE_SECURE` | no | `true` | `Secure` flag on the auth cookie. Leave on in production (TLS at the proxy); set `false` only for plain-HTTP local runs |
| `LOGIN_MAX_ATTEMPTS` | no | `5` | Login attempts allowed per client IP per minute (HTTP 429 beyond) |
| `LOGIN_MAX_FAILURES` | no | `10` | Failed password checks allowed per account per 15 minutes, whatever IP they come from. Beyond it the account refuses every password check (login, change password, teammate reset/removal) until the window passes or its password is reset |
| `IP_RETENTION_DAYS` | no | `7` | Days after a session ended at which the client IP of its orders is removed (the order itself stays). `0` keeps IPs for as long as the session exists. How long sessions are kept is each team's own setting, not an environment variable |
| `MAX_ORDERS_PER_SESSION` | no | `1000` | Orders one session accepts before answering 409 `session_full`. A safeguard against a leaked order link filling the database, not a feature |
| `DATABASE_PATH` | no | `/app/data/cpo.db` | Path to the SQLite database file |
| `CONFIG_PATH` | no | `/app/config/config.json` | Legacy credentials file — only read once, for the JSON→SQLite import |
| `DATA_DIR` | no | `/app/data` | Data directory (holds the database; legacy JSON session files are imported from here) |
| `CPO_UID` | no | `1000` | Numeric user id the container runs as. Read by `docker-compose.yml`, not by the app; it must own the mounted `config/` and `data/` folders. Do not use `0` (root). With plain `docker run`, pass `--user <uid>:<gid>` instead |
| `CPO_GID` | no | same as `CPO_UID` | Numeric group id the container runs as |
| `CPO_VERSION` | no | whatever was baked in at build | Version string shown in the UI. Overrides the baked-in value at **runtime** — applies on restart, no rebuild |
| `CPO_COMMIT` | no | whatever was baked in at build | Commit shown in the version tooltip. Same runtime-override behaviour |

Generate a strong secret with:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

### Version stamping

The version appears at the bottom of the CPO sidebar and in the admin header,
with the commit in its tooltip. It is set at either of two points:

| Variable | Kind | Applied at | Notes |
|---|---|---|---|
| `APP_VERSION` | build arg | `docker build` / `docker compose build` | Baked into the image. Used **verbatim** — set the whole string you want displayed, e.g. `1.5.0` |
| `GIT_COMMIT` | build arg | same | Baked in; shown in the tooltip |
| `CPO_VERSION` | runtime env | container start | Overrides the baked version, no rebuild needed |
| `CPO_COMMIT` | runtime env | container start | Overrides the baked commit |

`docker compose` reads all four from `.env` — the build args by variable
interpolation, the runtime ones via `env_file` — so stamping a build is just:

```bash
# .env
APP_VERSION=1.5.0
GIT_COMMIT=aa4887f
```

```bash
docker compose build && docker compose up -d
```

Leave the two build args empty (or omit them) and the app reports `dev` /
`unknown`; the tooltip is hidden while the commit is `unknown`.

> **Leave `CPO_VERSION`/`CPO_COMMIT` commented out unless you are using them.**
> They are runtime overrides, so — unlike the build args — an empty value is
> passed straight into the container and blanks the version out rather than
> falling back to what was baked in.

Reach for the runtime overrides when you want to correct the displayed version
on an image you do not want to rebuild.

> `APP_VERSION` replaced the earlier `APP_MAJOR`/`APP_BUILD` pair, which were
> concatenated as `${APP_MAJOR}.${APP_BUILD}` — putting a full version into
> either half produced a mangled string such as `1.1.5.0`.

---

## Data Storage

All data lives in a single SQLite database:

```
/app/data/
├── cpo.db                     # accounts, menus, sessions, orders
├── cpo.db-wal, cpo.db-shm     # SQLite write-ahead-log sidecar files
└── _migrated_json/            # archived legacy JSON files (after first-boot import)
```

Tables: `admins`, `teams`, `cpos`, `team_invites`, `menus`, `pizzas`, `sessions`,
`orders`. The schema is versioned with Alembic (`backend/migrations/`) and upgraded
automatically at startup.

`teams` owns the data — menus, sessions and the public ordering link all hang off
it — while `cpos` holds only login credentials, a `team_id` and the account's own
UI `language`, which is what lets several CPO logins share one team while each
reads the app in their own language (`admins.language` does the same for admins;
`NULL` in either means "follow the browser"). Teams and their first login are created in the
Admin panel; further logins join via invite link. No manual editing required.

**Backups**: while the container is running, use `sqlite3 /app/data/cpo.db ".backup /app/data/backup.db"`;
or stop the container and copy `cpo.db*` (including the `-wal` file).

---

## Architecture

```
┌─────────────────────────────────────────────────────┐
│                   Docker container                  │
│                                                     │
│  React SPA (built, served as static files)          │
│         │ /api/*                                    │
│         ▼                                           │
│  FastAPI (uvicorn)                                  │
│    ├── /api/auth      — login, logout               │
│    ├── /api/admin     — team & account management   │
│    ├── /api/cpo       — sessions, menus, summary,   │
│    │   │                team members & invites      │
│    │   └── /summary/sse  — Server-Sent Events       │
│    ├── /api/join      — redeem a team invite link   │
│    └── /api/orders    — public order submission     │
│                                                     │
│  SQLite (mounted volume)                            │
│    /app/data/cpo.db                                 │
└─────────────────────────────────────────────────────┘
```

**Key design decisions:**
- **Single container** — FastAPI serves both the API and the pre-built React bundle
- **SQLite, single file** — no database server; survives restarts via the volume mount; WAL mode keeps the live dashboard reads unblocked during order writes; ready for joins (statistics, multiple menus per team)
- **SSE, not polling** — the CPO dashboard subscribes to `GET /api/cpo/sessions/{id}/summary/sse`; orders from team members push events within ~1 second
- **Rate limiting in-process** — 1 order submission per IP per 5 seconds; resets on container restart (acceptable for MVP)
- **JWT in an HttpOnly cookie** — 14-day tokens; logout revokes the token on the server (for every device of that login) and clears the cookie. The admin and CPO guards re-check a `token_version` claim against the database, so a password change or reset revokes tokens already issued
- **Teams own the data, logins are separate** — every menu/session/order is scoped by `team_id`, not by the login that created it, so any of a team's CPOs sees the same board

---

## Session Lifecycle

```
[CPO creates session]
        │
        ▼
  upcoming ──► (start_time reached) ──► active
                                            │
                                  (end_time + grace_period)
                                            │
                                            ▼
                                         closed
```

- **Grace period** (default 2 min): orders submitted within 2 minutes after `end_time` are still accepted server-side. The team order page UI hides the form at `end_time`, but late network submissions are processed.
- **One active session per team**: creating a second session while one is active or upcoming returns HTTP 409 — the limit is per team, so a deputy cannot open a parallel session alongside a colleague's.

---

## Project Structure

```
cpo/
├── backend/            # FastAPI app
│   ├── main.py         # Entry point, middleware, router wiring
│   ├── routers/        # auth, admin, cpo, join, orders
│   ├── services/       # Business logic
│   ├── models.py       # Pydantic schemas
│   ├── storage.py      # SQLite persistence (SQLAlchemy Core)
│   ├── schema.py       # Table definitions
│   ├── db.py           # Engine + migration runner
│   ├── migrations/     # Alembic schema migrations
│   ├── json_migration.py # One-time legacy JSON import
│   ├── security.py     # JWT & auth helpers
│   └── tests/
├── frontend/           # React / Vite SPA
│   └── src/
│       ├── pages/      # LoginPage, AdminPanel, CPODashboard, TeamOrderPage, …
│       ├── components/
│       └── api.js      # API client
├── spec/               # Requirements & design reference
├── design/             # Wireframes
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

---

## API Overview

Full spec in [`spec/specification.md`](spec/specification.md).

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/auth/login` | none | Sets the JWT as an HttpOnly cookie; the body holds `role` and `expires_in` only |
| `POST` | `/api/auth/logout` | none | Clears the auth cookie |
| `GET` | `/api/version` | any login | Running version + commit (drives the version label) |
| `GET` | `/api/admin/cpos` | admin | List teams, each with its CPO logins nested |
| `POST` | `/api/admin/cpos` | admin | Create a team plus its first login |
| `PUT` | `/api/admin/cpos/{id}` | admin | Update one login's email |
| `DELETE` | `/api/admin/cpos/{id}` | admin | Delete a login; deleting a team's last one deletes the team |
| `POST` | `/api/admin/cpos/{id}/reset-password` | admin | Reset a CPO password |
| `PUT` | `/api/admin/teams/{id}` | admin | Rename a team |
| `GET` | `/api/admin/stats` | admin | Per-team usage stats |
| `GET/POST/DELETE` | `/api/admin/admins[/{id}]` | admin | Admin account management |
| `GET` | `/api/admin/me` | admin | Own admin profile (`id`, `username`, `language`) |
| `PATCH` | `/api/admin/language` | admin | Set own UI language (`null` = follow the browser) |
| `GET` | `/api/cpo/me` | cpo | Current login joined with its team (includes `unique_link`) |
| `POST` | `/api/cpo/unique-link/regenerate` | cpo | Replace the team's public order link; the old one stops working at once |
| `GET/DELETE` | `/api/cpo/team-members[/{id}]` | cpo | List or remove teammates (409 on the last one). `DELETE` takes a JSON body `{current_password}` — the caller's own password (401 if wrong) |
| `POST` | `/api/cpo/team-members/{id}/reset-password` | cpo | Reset a teammate's password. Body `{current_password, new_password}`; `current_password` is the caller's own (401 if wrong) |
| `GET/POST/DELETE` | `/api/cpo/team-invites[/{id}]` | cpo | Create, list or revoke invite links |
| `POST` | `/api/cpo/sessions` | cpo | Create session |
| `GET` | `/api/cpo/sessions` | cpo | List sessions |
| `POST` | `/api/cpo/sessions/{id}/close` | cpo | Force-close a session |
| `GET` | `/api/cpo/sessions/{id}/summary` | cpo | Fetch order summary |
| `GET` | `/api/cpo/sessions/{id}/summary/sse` | cpo\* | Live summary stream (SSE) |
| `GET/POST/PATCH/DELETE` | `/api/cpo/menus[/{id}]` | cpo | Menu CRUD (+ `/default`, `/export`, `/import`) |
| `GET/POST/PUT/DELETE` | `/api/cpo/menus/{id}/pizzas[/{pizza_id}]` | cpo | Menu item CRUD |
| `DELETE` | `/api/cpo/orders/{id}` | cpo | Delete an order |
| `PATCH` | `/api/cpo/orders/{id}/received` | cpo | Mark an order received |
| `GET/POST` | `/api/cpo/stats[/reset]` | cpo | Team statistics and counter reset |
| `PATCH` | `/api/cpo/team-name`, `/currency`, `/member-identifier` | cpo | Team settings |
| `PATCH` | `/api/cpo/retention-days` | cpo | How long closed sessions are kept (days, or `null` = forever); applied by an hourly job |
| `DELETE` | `/api/cpo/sessions/{id}` | cpo | Delete one closed session and its orders |
| `POST` | `/api/cpo/sessions/purge` | cpo | Delete all closed sessions dated before a day |
| `PATCH` | `/api/cpo/language` | cpo | Set own UI language (`null` = follow the browser) |
| `GET/POST` | `/api/join/{token}` | none | Inspect and redeem a team invite link |
| `GET` | `/api/orders/{link}` | none | Session status + menu |
| `POST` | `/api/orders/{link}/submit` | none | Submit order (rate-limited) |

\* The SSE endpoint also accepts `?token=<jwt>` because browser `EventSource` cannot send custom headers.

---

## Security Notes

- Passwords hashed with Argon2id (19 MiB, 2 iterations, 1 lane); at most 256 bytes. Hashes from before the move (bcrypt) still verify and are replaced at their owner's next login
- `Strict-Transport-Security` sent whenever `COOKIE_SECURE` is on (the default)
- The archived legacy `config.json.migrated` keeps no password hashes
- JWT signed with HS256; set a strong `JWT_SECRET` in production
- Browsers authenticate via an `HttpOnly; Secure; SameSite=strict` cookie (not readable from JS, so XSS cannot exfiltrate the token); `Authorization: Bearer` is still accepted for API clients
- Request bodies are capped at 1 MB (HTTP 413 above that)
- Rate limiting: 1 submission per IP per 5 seconds (in-process, resets on restart)
- Team ordering links are 16+ character random alphanumeric strings — hard to guess
- CORS: restrict `ALLOWED_ORIGINS` to your domain in production

---

## Deployment Checklist

- [ ] Set a strong `JWT_SECRET` environment variable
- [ ] Mount `/app/data` as a persistent volume (keep `/app/config` mounted for the release that imports a legacy JSON install; it can be dropped afterwards)
- [ ] Point a reverse proxy (nginx, Caddy) at port 8002 and terminate TLS there
- [ ] Set `TRUSTED_PROXY` to the reverse proxy IP — **required behind a proxy**, otherwise rate limiting degrades to a single global bucket and recorded client IPs are all the proxy's
- [ ] Set `ALLOWED_ORIGINS` to your domain
- [ ] Set up log rotation for container stdout

---

## Roadmap

Possible improvements beyond the current MVP:

**Menu**
- [x] Multiple named menu lists (e.g. per-occasion or per-pizzeria)
- [ ] CSV import of pizza list (JSON import/export is available today)
- [ ] Sorting pizzas in the menu list

**Dashboard**
- [x] Sorting the order table by column
- [ ] Show/hide columns: timestamp and IP address

**Sessions & Teams**
- [x] Multiple CPOs sharing one team
- [x] Magic link / one-time-token for self-service CPO account creation

**Settings (per CPO)**
- [ ] Default session duration and mode (predefined time slots vs. manual)
- [ ] Default grace period

**Admin**
- [ ] Activity stats: flag teams with no sessions in the last N days

**Infrastructure**
- [x] Switch storage from JSON files to SQLite

---

## License

MIT
