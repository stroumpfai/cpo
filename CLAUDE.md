# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**CPO (Chief Pizza Officer)** is a team pizza ordering web application. It enables a "Chief Pizza Officer" to open time-bound ordering sessions, team members to submit orders via a unique link (no login), and the CPO to view real-time order summaries and export data.

Three roles:
- **Admin** — manages CPO accounts and other admin accounts (login-required); multiple admins supported, each can change their own password
- **CPO** — manages one team, opens/closes sessions, curates pizza menu, views live order board (login-required); a team can have several CPO accounts (e.g. a deputy covering holidays), all equal peers
- **Team Member** — visits a unique team link, selects pizzas, submits order (no login)

## Technology Stack

| Layer | Choice |
|---|---|
| Frontend | React (SPA, bundled and served by FastAPI) |
| Backend | FastAPI (Python 3.14) with uvicorn |
| Auth | JWT (HS256, 14-day expiry) |
| Storage | SQLite (`/app/data/cpo.db`, SQLAlchemy Core + Alembic migrations) |
| Real-time | Server-Sent Events (SSE) for live order updates |
| i18n | i18next + react-i18next (`en`, `de-CH`, `fr-CH`, `it-CH`, bundled statically) |
| Containerization | Single Docker container, `python:3.14-alpine` (musl; every dependency must ship a musllinux wheel) |

## Architecture

### Backend (FastAPI)
- **Structure**: Modular FastAPI app with routers for auth, admin, CPO, and team endpoints
- **Authentication**: JWT tokens issued on login, required for admin/CPO routes
- **Storage**: SQLite at `/app/data/cpo.db` (override with `DATABASE_PATH`).
  - `backend/storage.py` is the only persistence layer (SQLAlchemy Core); it accepts/returns the Pydantic models from `models.py`
  - Tables in `backend/schema.py`: `admins`, `teams`, `cpos`, `team_invites`, `menus`, `pizzas`, `sessions`, `session_menus`, `orders`; schema versioned via Alembic (`backend/migrations/`), upgraded at startup
  - **`teams` owns the data, `cpos` is just a login**: `menus.team_id` and `sessions.team_id` reference `teams.id`; each `cpos` row carries a `team_id` FK, so several logins share one team's menus/sessions/orders
  - `cpos.language` and `admins.language` (both nullable text, migration `0007_language`) hold the account's UI language; `NULL` = follow the browser
  - `cpos.last_login_at` and `admins.last_login_at` (both nullable text, migration `0011_last_login`) hold the last successful sign-in; `NULL` = none recorded (see decision 21)
  - Legacy JSON installs (`config.json` + `/app/data/{cpo_id}/*.json`) are imported once at startup by `backend/json_migration.py`, then archived — `config.json.migrated` with its password hashes blanked. The importer refuses a config that still holds the placeholders (or the old public hashes) of `config/config.example.json`
- **Real-time**: SSE endpoint streams summary updates to connected CPO dashboards

### Frontend (React)
- **Layout**: Sidebar nav + main content area (authenticated routes show sidebar)
- **State**: React `useState` + `useEffect` (no global state library)
- **Routing**: Six main routes (see Routes section below)
- **Real-time**: `EventSource` API connected to SSE endpoint during active sessions
- **Copy**: no literals in JSX — every string goes through `useTranslation()`'s `t()` (see Internationalization below)

### Internationalization
- **Locales**: `en` (default, fallback and source of truth), `de-CH`, `fr-CH`, `it-CH`. Exactly these four tags everywhere — DB column, API literal, JSON filenames, i18next keys, `localStorage`. Swiss conventions: `de-CH` never uses `ß` (always `ss`), dates render `01.08.2026`, prices stay `12.50` in all four
- **Module**: `frontend/src/i18n/` — `locales.js` (the `LOCALES` registry: `{ tag, label, resource }`, plus `DEFAULT_LOCALE`/`SUPPORTED_TAGS`), `index.js` (i18next init + `applyLanguage`/`applyAccountLanguage`), `detect.js`, `storage.js` (the `cpo_lang` mirror), `apiError.js`, `locales/*.json`. Resources are bundled statically — no lazy loading, no Suspense
- **Detection order**, first hit wins: `localStorage['cpo_lang']` → the account's `language` (from `GET /api/cpo/me` or `GET /api/admin/me`; `null` = no opinion) → `navigator.languages` (exact tag, then primary subtag, so `de`/`de-DE`/`de-AT` → `de-CH`) → `en`. The localStorage mirror exists so a reload applies the account language *before* the profile fetch resolves, instead of flashing English
- **Where the preference lives**: CPOs set it in CPOSettings' "Your preferences" card (`PATCH /api/cpo/language`), admins in AdminPanel's "My account" section (`PATCH /api/admin/language`). Both write the login's own row and apply immediately — neither logs the user out. Public pages have no account, so `components/LanguageSwitcher.jsx` (order page, join page, login page) writes the localStorage mirror instead
- **Key namespaces**: one JSON file per language, nested one level — `common`, `nav`, `order`, `auth`, `dashboard`, `session`, `menus`, `stats`, `team`, `settings`, `admin`, `errors`. Plurals use i18next suffixes (`plateCount_one`/`plateCount_other`), interpolation uses `{{name}}`
- **Adding a language** (the `LOCALES` registry is the only extension point): copy `en.json`, translate every value, add one row to `LOCALES`, extend the `Language` literal in `backend/models.py`, run `npm test`. `src/test/i18n/parity.test.js` names every missing/extra key, empty value, mismatched placeholder, and any `ß` in `de-CH`; `backend/tests/test_error_codes.py` checks every error code has an `errors.<code>` message. See README → *Adding a language*
- **Dates**: `frontend/src/utils/format.js` (`formatDate`/`formatIsoDate`/`formatTime`/`formatDateTime`) — always pass `i18n.language`, never `undefined` (that is the browser's locale, not the user's choice). Prices keep `toFixed(2)`

### Data Models
See `spec/specification.md` §7 for full schemas. Key entities:
- **Session**: Time-bound ordering window (start, end, optional 2-min grace period); references the menu(s) it serves via `session_menus` (a join table, live — no snapshot). A session serves exactly one menu unless the team's `allow_multiple_menus` setting is on, in which case it can serve several at once (one delivery service each)
- **Order**: Single pizza for one member; multiple pizzas = multiple order rows. Snapshots `pizza_name`/`pizza_price` and, since multi-menu sessions, `menu_id`/`menu_name` — the menu the pizza was picked from, so per-menu history survives that menu being renamed or deleted later
- **Member identity**: `orders.member_name` holds either a display name or an email address, depending on the owning team's `member_identifier` setting. Values are stripped in both modes; emails are validated (RFC 5322, no DNS lookup) and lower-cased before storage
- **Team**: The unit that owns everything — `team_name`, the public `unique_link`, `currency`, `member_identifier`, `stats_reset_at`, `allow_multiple_menus`, `retention_days`, plus all menus/sessions/orders. One or more CPO logins belong to it
- **CPO login**: Credentials only (`username`, `email`, `password_hash`, `token_version`, `last_login_at`) plus a `team_id` and a personal `language` (`"en" | "de-CH" | "fr-CH" | "it-CH" | null`). All logins on a team are equal peers
- **Admin account**: `username`, `password_hash`, `token_version`, `last_login_at`, plus the same personal `language` (`null` = follow the browser)
- **Team invite**: Single-use, 24h-expiry token (`config.TEAM_INVITE_EXPIRY_HOURS`) letting a new CPO self-register onto an existing team via the public `/join/{token}` page
- **Menu**: Multiple named menus per team (each: name, website URL, item list); exactly one is the default while any exist; persists across sessions
- **Summary**: Two views — "orders per person" (with IPs/names for CPO oversight) and "consolidated for pizzeria" (anonymized counts)

## Key Requirements & Constraints

### Security
- **Rate limiting**: Max 1 order submission per IP per 5 seconds (HTTP 429 if exceeded)
- **Login limits**: 5 attempts per IP per minute, plus 10 *failed* password checks per account per 15 minutes regardless of IP (`backend/login_guard.py`). The account limit covers every password check — login, both change-password endpoints, and the own-password confirmation on teammate reset/removal — and answers 429 `too_many_logins` even for the right password and for unknown usernames. A password reset by an admin or teammate lifts it
- **IP tracking**: CPO sees client IP in order summary (identifies coordinated spam); the IP is blanked `IP_RETENTION_DAYS` (7) after the session ended
- **Session link**: Random alphanumeric 16+ chars, unique per team (prevents guessing); any CPO of the team can replace it from Settings if it leaks
- **Password hashing**: Argon2id (`ARGON2_*` in `backend/config.py`: 19 MiB, 2 iterations, parallelism 1). New passwords are capped at 256 bytes (422 `password_too_long`). bcrypt hashes from before the move still verify and are replaced at the next successful login (see decision 20)
- **Order cap**: a session accepts at most `MAX_ORDERS_PER_SESSION` (1000) orders, then 409 `session_full`
- **Transport**: `Strict-Transport-Security: max-age=31536000` on every response while `COOKIE_SECURE` is on
- **Input validation**: Sanitize all user inputs; validate pizza prices ≥ 0.01, name/pizza name required

### Session Lifecycle
- **Automatic opening**: Session opens at specified start time
- **Automatic closing**: Session closes 2 min after specified end time (grace period)
- **Status**: Active session = orders accepted; closed session = reject all submissions, show "Session is closed"
- **One per team**: Only one active session per CPO/team at any time; multiple teams can run in parallel

### Order Model
- **Add-to-cart**: Team members add multiple pizzas in one submission; creates one order row per pizza
- **No modification post-submit**: End-users cannot edit/cancel after submission; CPO can delete individual orders
- **Quantity fixed**: Always 1 pizza per order row (users add multiple rows for multiple pizzas)

### UI/UX
- **Responsive**: Mobile-first, works on 320px+ widths
- **Design tokens**: See `design/README.md` for colors, typography, spacing (tomato red accent `#d7372b`, clean minimal aesthetic)
- **Wireframes**: `design/wireframes.html` shows all screens (low-fidelity reference only; implement with clean production styling)

## Development Setup

### Prerequisites
- Python 3.14+
- Node.js 22.22.2+ or 24.15+ (if building frontend separately; jsdom 31 sets this floor, i18next 27 and vitest 5 need 22+)
- Docker (for containerization)

### Backend Setup
```bash
# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements-dev.txt   # runtime + test tools; the image installs requirements.txt only

# Run development server
uvicorn main:app --reload --host 0.0.0.0 --port 8000

# Run tests (if added)
pytest
```

### Frontend Setup
If building frontend separately (before bundling into FastAPI):
```bash
cd frontend
npm install
npm run dev      # Dev server
npm run build    # Production bundle
```

### Configuration
- **config.json** format: See `spec/specification.md` §11.3 (legacy bootstrap; storage is SQLite now)
- **Environment**: `JWT_SECRET` is required and must be at least 32 characters — the app refuses to start without it, with a shorter one, or with the `change-me…` documentation placeholder. Optional: `CONFIG_PATH`, `DATA_DIR`, `DATABASE_PATH`, `COOKIE_SECURE`, `ALLOWED_ORIGINS`, `TRUSTED_PROXY`, `LOGIN_MAX_ATTEMPTS` (default 5, per IP per minute), `LOGIN_MAX_FAILURES` (default 10, per account per 15 minutes), `IP_RETENTION_DAYS` (default 7, 0 = keep), `MAX_ORDERS_PER_SESSION` (default 1000), `CPO_VERSION`/`CPO_COMMIT`, and `CPO_UID`/`CPO_GID` (compose only: the non-root user the container runs as, default 1000) (see README → *Environment variables*)

## Directory Structure (Expected)

```
cpo/
├── spec/                      # Specification & design (read-only reference)
│   ├── specification.md       # Full API, data models, requirements
│   └── vision.md
├── design/                    # Wireframes & design reference (read-only)
│   ├── wireframes.html
│   ├── screens.jsx
│   └── README.md
├── backend/                   # FastAPI app
│   ├── main.py                # App entry point
│   ├── requirements.txt        # Python dependencies
│   ├── routers/               # API route modules (auth, admin, cpo, orders)
│   ├── services/              # Business logic (session, order, menu mgmt)
│   ├── models.py              # Pydantic schemas
│   ├── error_codes.py         # AppError + the CODES frozenset
│   ├── config.py              # Config loader, constants
│   └── tests/
├── frontend/                  # React app (optional, if built separately)
│   ├── src/
│   │   ├── i18n/              # i18next setup + locales/{en,de-CH,fr-CH,it-CH}.json
│   │   └── test/              # Vitest suites
│   ├── e2e/                   # Playwright specs + fixtures
│   ├── public/
│   └── package.json           # `npm run build` outputs straight to backend/dist/
├── Dockerfile
├── docker-compose.yml         # Optional: for local dev
└── CLAUDE.md
```

## Routes & Screens

| Path | Component | Auth | Key Behavior |
|---|---|---|---|
| `/login` | Login | none | Shared form; redirects to `/admin` (Admin) or `/dashboard` (CPO) after JWT issued |
| `/admin` | AdminPanel | Admin JWT | Team management, grouped by team with its member logins nested, each with its last login (date and time, or "Never"): create a team (+ its first login), rename a team, edit a login's email, reset a login's password, delete a login (deleting a team's last login deletes the team and its data). An "Administrators" section manages admin accounts, and a "My account" card holds own password change + UI language |
| `/dashboard` | CPODashboard | CPO JWT | Order summary with live SSE updates; two tabs (per-person + pizzeria consolidated). Every column header sorts (per-person defaults to newest first, pizzeria to plate A→Z); each tab keeps its own sort and print reproduces both |
| `/dashboard/new-session` | NewSession | CPO JWT | Create session: date, start time, end time, grace period (2 min default), menu dropdown (default menu preselected; blocked with no menus) |
| `/dashboard/menus` | Menus | CPO JWT | Manage menus: create/rename/delete/set-default; per-menu item editor (add/edit/delete items, website URL, export/import). `/dashboard/pizzas` redirects here |
| `/dashboard/stats` | CPOStats | CPO JWT | Team statistics: last 5 sessions (any status) with item counts, per-menu top 3 plates/people, general totals (sessions, distinct members/plates, per-menu use count), "Reset counters" action; a delete button on each closed session and a "Delete old sessions" card (all closed sessions before a chosen day) |
| `/dashboard/team` | TeamMembers | CPO JWT | Self-service peer management: list teammates (own row marked "you"), reset a teammate's password, remove a teammate or leave (blocked when only one remains) — both ask for the acting CPO's own password inline, generate/copy/revoke invite links |
| `/dashboard/settings` | CPOSettings | CPO JWT | Team settings (name, currency, member identifier, how long past sessions are kept) and a personal "Your preferences" card holding the UI language; an "Order link" card showing the public link with a "Generate a new link" action (confirm dialog, takes effect at once); separate "Change password" form (that one signs you out, the settings above do not) |
| `/orders/:link` | TeamOrderPage | none | Team member: enter name **or email** (per the team's `member_identifier`), pick pizza, add to cart, submit; the value is remembered in localStorage per team link, with a "not you? clear" link; shows session status; language switcher in the header |
| `/join/:token` | JoinPage | none | Invite redemption: shows the inviting team's name, then username/email/password signup; on success the new CPO is auto-logged-in and lands on `/dashboard`. 404 view for an unknown, expired or already-used token |

## Key API Endpoints

See `spec/specification.md` §9 for full spec. Essential endpoints:

**Auth**
- `POST /api/auth/login` — (503 `not_initialized` while the database has no admin account) Shared admin/CPO login → sets the JWT as the httpOnly `cpo_token` cookie; the body is `{role, expires_in}` only (no token — non-browser clients read the `Set-Cookie` header)
- `POST /api/auth/logout` — bumps the account's `token_version` (so the token is dead on the server, on every device of that login) and clears the cookie; always 200

**Admin endpoints** (authenticated)
- `GET /api/admin/cpos` — teams, each with its member logins nested (each login carries `last_login_at`, as does every row of `GET /api/admin/admins`); `POST /api/admin/cpos` — create a team plus its first login
- `PUT /api/admin/cpos/{id}` — update one login's email; `PUT /api/admin/teams/{team_id}` — rename a team
- `DELETE /api/admin/cpos/{id}` — delete a login; deleting a team's last login deletes the team (menus/sessions/orders cascade)
- `POST /api/admin/cpos/{id}/reset-password` — reset one login's password
- `GET/POST /api/admin/admins`, `DELETE /api/admin/admins/{id}` — admin account management (cannot delete self or the last admin)
- `POST /api/admin/admins/{id}/reset-password` — peer reset (forbidden on own account; use change-password)
- `POST /api/admin/change-password` — change own password (requires current password; revokes existing tokens)
- `GET /api/admin/me` — own profile (`id`, `username`, `language`)
- `PATCH /api/admin/language` — set own UI language (`"en" | "de-CH" | "fr-CH" | "it-CH" | null`; `null` clears it back to browser detection, 422 on any other value); returns the refreshed profile

**CPO endpoints** (authenticated)
- `GET /api/cpo/me` — Current CPO login joined with its team (`team_id`, `team_name`, `unique_link`, `currency`, `member_identifier`, `allow_multiple_menus`, `retention_days`, `language`)
- `GET /api/cpo/team-members` — teammates (own row flagged `is_self`); `DELETE /api/cpo/team-members/{id}` — remove one (409 on the team's last member; JSON body `{current_password}`); `POST /api/cpo/team-members/{id}/reset-password` — peer reset (`{current_password, new_password}`). `current_password` is the caller's own; wrong → 401 `current_password_incorrect`
- `GET/POST /api/cpo/team-invites`, `DELETE /api/cpo/team-invites/{id}` — create/list/revoke invite links (list shows pending only: unused and unexpired)
- `PATCH /api/cpo/team-name`, `PATCH /api/cpo/currency` — team settings
- `POST /api/cpo/unique-link/regenerate` — replace the team's public order link with a fresh random one (returns the refreshed `CPOResponse`). The old link 404s immediately, including for a session that is open; nothing else about the team changes
- `PATCH /api/cpo/member-identifier` — what the public form asks members for (`"name" | "email"`; 422 on any other value)
- `PATCH /api/cpo/allow-multiple-menus` — whether a session can serve more than one menu at once (bool); default off, preserves the single-menu flow for every team that never touches it
- `PATCH /api/cpo/retention-days` — how long the team's closed sessions are kept (`1`–`3650` days, or `null` = forever, the default; 422 otherwise). Only stores the period; the hourly retention job does the deleting
- `PATCH /api/cpo/language` — this login's own UI language (`"en" | "de-CH" | "fr-CH" | "it-CH" | null`; `null` = follow the browser, 422 on any other value); updates by `user_id`, not `team_id`, and returns the refreshed `CPOResponse`
- `POST /api/cpo/change-password` — change own password
- `POST /api/cpo/sessions` — Create session (optional `menu_ids`; omitted → default menu; empty list → 422 `menu_ids_required`; more than one id → 422 `multiple_menus_not_allowed` unless the team's `allow_multiple_menus` is on; 422 `no_menus` when the team has no menus at all)
- `DELETE /api/cpo/sessions/{session_id}` — delete one closed session and its orders (409 `session_not_closed` while it is upcoming or open)
- `POST /api/cpo/sessions/purge` — body `{before: "YYYY-MM-DD"}`; deletes the team's closed sessions dated before that day and returns `{deleted}`. Upcoming and open sessions are skipped whatever the date
- `GET /api/cpo/sessions/{session_id}/summary` — Fetch summary (both views)
- `GET /api/cpo/sessions/{session_id}/summary/sse` — Stream updates via SSE (429 `too_many_streams` beyond 5 open streams per login; the stream ends when the login is signed out or removed)
- `GET/POST /api/cpo/menus`, `PATCH/DELETE /api/cpo/menus/{id}` — menu CRUD (DELETE → 409 if an active/upcoming session uses it; deleting the default promotes the oldest remaining)
- `POST /api/cpo/menus/{id}/default` — set default menu
- `GET/POST /api/cpo/menus/{id}/pizzas`, `PUT/DELETE /api/cpo/menus/{id}/pizzas/{pizza_id}` — item ops
- `GET /api/cpo/menus/{id}/export`, `POST /api/cpo/menus/{id}/import` — portable menu JSON
- `GET /api/cpo/stats` — recent sessions (up to 5), per-menu top-3 plates/people + use count, general totals; all figures respect `stats_reset_at`
- `POST /api/cpo/stats/reset` — sets `stats_reset_at` to now (returns the refreshed stats); deletes no session/order data, only shifts the counting cutoff

**Team endpoints** (no auth)
- `GET /api/orders/{unique_link}` — Session status + available pizzas (each tagged with its `menu_id`/`menu_name`) + every serving menu's `pizzeria_url` (`menus[]`) + `member_identifier`
- `POST /api/orders/{unique_link}/submit` — Submit order (rate-limited 1 per IP per 5s). 400 when the identity is empty after stripping, over its per-mode length cap (100 names / 254 emails), or — in email mode — not a valid address

**Join endpoints** (no auth)
- `GET /api/join/{token}` — the inviting team's name; 404 if the token is unknown, expired or used
- `POST /api/join/{token}` — redeem: creates a CPO login on that team and returns a `LoginResponse` (+ auth cookie) for auto-login. 409 on duplicate username/email, 422 on a weak password, 404 on an invalid token

## Important Design Decisions

1. **Single container**: All code (backend + frontend bundle) runs in one Docker container; no microservices
2. **SQLite, not a DB server**: Single-file database in the existing data volume; WAL mode + busy_timeout handle the app's thread concurrency; schema is multi-menu-ready (menus table separate from pizzas) for future features
3. **No order modification by users**: CPO has full control; users contact CPO if they change mind
4. **Quantity = 1 per row**: Users add multiple pizzas by submitting multiple times; simplifies model
5. **IP tracking + rate limit**: Combined defense against spam; CPO can manually review/delete suspicious orders
6. **SSE, not polling**: Real-time updates without constant client requests; reduces server load
7. **JWT, 14-day expiry** (`config.JWT_EXPIRY_DAYS`): Reasonable for internal teams; login required after expiry
8. **No timezone support**: Prototype simplification; all times local to server
9. **Member identity is one column, read live**: `orders.member_name` stores a name or an email; there is no per-order mode column, and the team's setting is read per request rather than snapshotted onto the session. Flipping it mid-session therefore leaves a mix of names and emails in that session — accepted, because there is no name→email mapping to convert existing rows with, and the CPO can delete and re-add affected orders
10. **Team identity is separate from login identity**: the JWT's `sub` is still the login's own id, but `require_cpo` resolves it to a `team_id` that every menu/session/order/stats query scopes on (`CurrentUser.team_id`). Password and self/peer checks use `user_id`; everything else uses `team_id`. Migration 0006 reuses each pre-existing CPO's id as its new team's id, so no `menus`/`sessions` FK value had to be rewritten
11. **All CPO logins on a team are equal peers**: no owner/deputy hierarchy — any member can run sessions, edit menus, invite teammates, remove a teammate, and reset a peer's password. The only asymmetry is that a team must keep at least one login (mirrors the "cannot delete the last admin" guard). Nothing records *which* login performed an action; per-action attribution was deliberately left out
12. **Invite links, not emailed invitations**: the app sends no email, so joining is a shareable single-use link (24h expiry) redeemed on a public page. `storage.redeem_invite` marks the invite used (only while `used_at` is still NULL) and inserts the new login in one transaction, making redemption race-safe; a duplicate caught by the database rolls the invite back to unused
13. **Error responses carry a code, and `detail` stays English**: failures return `{detail, code, params}` — `code` is a stable snake_case string from `backend/error_codes.py`'s `CODES` frozenset, `params` holds the interpolated values (`{"max": 100}`, `{"seconds": 5}`). The client translates `errors.<code>` with `params` and falls back to `detail`. `detail` is deliberately left as an English string rather than becoming a structured object: existing pytest assertions read `r.json()["detail"]`, API clients depend on it, and it is the only sensible fallback for a code the frontend does not know yet. `code`/`params` are purely additive; a plain `HTTPException` still produces FastAPI's default shape
14. **Language is a per-login preference, not a team setting**: it lives on `cpos.language`/`admins.language` and is updated by `user_id` — contrast `member_identifier` and `currency`, which live on `teams` and are updated by `team_id`. Two CPOs on the same team can read the app in different languages; what the *team* asks members for is shared. On the public order page there is no account at all, so the choice lives only in the `cpo_lang` localStorage mirror
15. **Multi-menu sessions: one join table, one code path, opt-in by default**: `sessions.menu_id` (a single FK) was replaced outright by `session_menus` (session_id, menu_id), used uniformly whether a session serves one menu or several — a single-menu session just gets one row, so there is no separate code path for the common case. The team-level `allow_multiple_menus` setting (default off) only gates how many ids `POST /cpo/sessions` will accept; it doesn't change how sessions are stored or read. `orders.menu_id`/`menu_name` are an order-time snapshot (no FK, like `pizza_name`/`pizza_price`) so per-menu stats and the pizzeria summary's per-menu split stay correct even after a menu is renamed or deleted — `session_menus` itself is only consulted for "which menus does this session currently offer" (submission-time validity, the "menu in use" 409 check, and per-menu `use_count`), never for historical aggregation

16. **Account writes are single-row, never a config snapshot**: `load_config()` is fine for reading, but every change to `admins`/`teams`/`cpos` goes through a targeted storage function (`set_cpo_password`, `set_admin_password`, `insert_team_with_cpo`, `set_cpo_email`, `delete_cpo`, `delete_team_member`, `delete_admin`, `redeem_invite`, `update_*_fields`). `save_config()` writes back every account and deletes what its snapshot lacks, so a request holding a stale snapshot (password hashing keeps it stale for hundreds of milliseconds) used to revert other requests' password changes and delete teams created meanwhile; it now exists only to seed tests, and `tests/test_account_writes.py` fails if a service or router references it. Password changes bump `token_version` in SQL, "keep at least one" guards live inside the DELETE statement, and duplicates that slip past the service pre-checks surface as `storage.AccountConflict` → 409

17. **Sensitive peer actions re-ask for the password; a wrong one is a 401 that does not sign you out**: resetting or removing a teammate (or leaving) requires the acting CPO's own `current_password`, checked by `cpo_service.require_own_password` — the peer model (#11) stays, but a signed-in browser alone can no longer take over a team. The failure is 401 `current_password_incorrect`, same as change-password; `frontend/src/api.js` treats every other 401 as an expired session (clear auth, go to `/login`) and lets this one through to the form that asked. Admin-side resets are not re-confirmed

18. **Logout revokes, and one `token_version` per account means it revokes everywhere**: logout bumps `token_version` (only while the account is still at the version inside the presented token, so a stale token cannot sign out its successors). There is no per-device session table, so signing out on one device signs that login out on all of them — accepted for the simplicity. Open dashboard streams notice within `SSE_RECHECK_SECONDS` (15 s) and end; each login may hold `SSE_MAX_STREAMS_PER_LOGIN` (5) streams, and the one-time SSE token carries the `token_version` of the session that requested it

19. **Retention: IPs go after a week, sessions only when the team says so**: `services/retention_service.py` runs at startup and every hour. It blanks `orders.client_ip` (to `''`, the column is NOT NULL) `IP_RETENTION_DAYS` after a session ended — a deployment-wide rule, because the IP only serves to spot spam while the session runs. Deleting whole sessions is the team's choice: `teams.retention_days` (NULL = keep forever, the default, so an update never deletes data unannounced), set in Settings; saving it only stores the period and the next run applies it. The same module backs the manual actions on the Stats page (delete one session, delete all before a day). Only closed sessions are ever touched, and "ended" is the scheduled end plus grace even for a session force-closed early — erring on the side of keeping. Deleted sessions vanish from statistics; nothing is anonymised and kept

20. **Argon2id, with bcrypt hashes upgraded at login rather than converted**: `utils.hash_password` only produces Argon2id; `utils.verify_password` dispatches on the stored prefix (`$argon2…` or legacy `$2…`) and treats anything else as a mismatch. A hash cannot be converted without the password, so the move happens in `POST /api/auth/login`, the one place the plain password is at hand: after a successful check, `utils.needs_rehash` (bcrypt, or Argon2 with parameters below the configured ones) triggers `storage.upgrade_password_hash`. That write deliberately does **not** bump `token_version` — the password did not change, so no device is signed out — and only applies while the row still holds the hash that was verified, so it cannot undo a concurrent password change. Accounts that never log in keep their bcrypt hash, which is why `bcrypt` stays in `requirements.txt`; drop it once no `password_hash` starts with `$2`. The parameters are the OWASP baseline rather than argon2-cffi's 64 MiB default because login runs in the thread pool and memory is per hash in progress. An image older than this change cannot verify Argon2 hashes, so rolling back locks out every account that has logged in since. The legacy JSON importer still expects bcrypt hashes — that is all a pre-SQLite `config.json` ever held

21. **Last login is one column, shown to admins only; attempts go to the log, not the database**: `POST /api/auth/login` writes `last_login_at` through `storage.record_login` after the password check — a single-row write that leaves `token_version` alone. Redeeming an invite signs the new login in, so it sets the column too. Only the admin responses carry it (`AdminTeamMemberResponse`, `AdminResponse`); `TeamMemberResponse`, which teammates see, deliberately does not. Accounts from before migration 0011 show "Never" until they next sign in — there was nothing to backfill from. Because tokens live 14 days, this is the last *sign-in*, not the last activity. Every attempt also writes one line to the `uvicorn.error` logger — `Login succeeded` (info), `Login failed (invalid credentials)` and `Login blocked (too many attempts)` (warning) — with the username (`%r`, so it cannot forge lines) and client IP, never the password. There is no login-history table: the container log is the history, and its retention is the deployment's business

## Common Development Commands

```bash
# Backend
python -m uvicorn main:app --reload              # Dev server with auto-reload
python -m pytest tests/ -v                        # Run all tests
python -m pytest tests/test_orders.py::test_name # Run single test
python -m black backend/                          # Format code
python -m flake8 backend/                         # Lint code

# Frontend (if separate build)
npm run dev                                       # Dev server
npm run build                                     # Production bundle
npm test                                          # Vitest unit tests (incl. locale parity)
E2E_PORT=8123 npx playwright test                 # E2E — must be a FREE port, see below

# Docker — APP_VERSION/GIT_COMMIT stamp the version shown in the UI.
# APP_VERSION is used verbatim; omitted they default to "dev"/"unknown".
# CPO_VERSION set at runtime (e.g. in .env) overrides the baked-in value.
docker build --build-arg APP_VERSION=1.5.0 \
             --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) -t cpo-app .
docker run -v /path/to/config:/app/config -v /path/to/data:/app/data -p 8000:8000 cpo-app
APP_VERSION=1.5.0 GIT_COMMIT=$(git rev-parse --short HEAD) docker compose build
```

## Testing Strategy

- **Unit tests**: Router logic, session/order/menu services
- **Integration tests**: End-to-end order submission (session open → submit → summary updates)
- **Rate limiting**: Verify 429 response after 1 submission per IP per 5s
- **Session auto-close**: Verify session closes 2 min after end_time
- **Translation parity**: `frontend/src/test/i18n/parity.test.js` (key/placeholder/empty-value checks, no `ß` in `de-CH`) and `backend/tests/test_error_codes.py` (every code has an `errors.<code>` message in `en.json`)
- **Playwright E2E** (`frontend/e2e/`): `ordering.spec.js` covers login routing, the ordering flow, closed sessions, rate limiting, admin/menu/session management and email mode; `i18n.spec.js` walks the order page in German and proves the account language survives a login from a clean browser context. Fixtures in `e2e/fixtures.js` seed through the API and reset the SQLite rows between tests
  - The suite starts its own backend on `E2E_PORT` against a temp `DATA_DIR`, but `reuseExistingServer` is on outside CI: **run it on a free port** or it will silently drive — and wipe — whatever is already listening (a dev container on 8002, for example). It also needs the gitignored `config/test-config.json` (admin credentials the fixtures seed)
- **Manual E2E**: Walk the wireframe screens in a browser for anything the suites do not cover

## Security Checklist

- [ ] Argon2id password hashing (≥ 19 MiB, 2 iterations); legacy bcrypt hashes upgraded at login
- [ ] JWT validation on protected routes
- [ ] Rate limiting on `/api/orders/{link}/submit` (1 per IP per 5s)
- [ ] Client IP captured with each order
- [ ] Input validation: member name/pizza name required, price ≥ 0.01, duplicate pizza names rejected
- [ ] Session link: random alphanumeric 16+ chars, unique per team
- [ ] CORS: restrict to same-origin (or configured domains)
- [ ] No sensitive data in URLs (e.g., session ID not in query string)

## File Storage Layout

```
/app/data/
├── cpo.db                   # SQLite database: admins, teams, cpos, team_invites, menus, pizzas, sessions, orders
├── cpo.db-wal, cpo.db-shm   # WAL sidecar files
└── _migrated_json/          # archived legacy JSON tree (after one-time import)
```

Legacy layout (pre-SQLite, imported on first boot then archived): `/app/config/config.json`
for credentials, `/app/data/{cpo_id}/menu.json` + `{session_id}.json` for data.

## Future Enhancements (Out of Scope)

See `spec/specification.md` §12. Examples: database integration, email notifications, payment processing, analytics.

## References

- **Full specification**: `spec/specification.md` (9 sections: roles, sessions, orders, menus, summaries, data models, API, non-functional requirements, deployment)
- **Design reference**: `design/README.md` + `design/wireframes.html` (all 9 screens with interactions, design tokens)
- **Vision**: `spec/vision.md` (high-level overview)
