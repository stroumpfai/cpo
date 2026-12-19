# Pending dependency updates

Open items first; finished work is kept below only for the details that still matter
when touching those packages again. The full story of each upgrade is in `git log`.

**Before any upgrade, run all three suites:**
`JWT_SECRET=<any 32+ byte hex> venv/bin/python -m pytest` (from `backend/`),
`npm test` and `E2E_PORT=<free port> npx playwright test` (from `frontend/`).

---

## Open

| Package | Current | Latest | Notes |
|---|---|---|---|
| react-router-dom → react-router | 7.18.8 | react-router 8.x | `react-router-dom` stops at 7.x and is now only a re-export of `react-router`. Moving means a mechanical import rename (~17 files). Not urgent while 7.x still gets security fixes |

**Related, not a dependency bump:** E2E `ordering.spec.js` Scenario 8 builds its "valid"
session from `start = now`, `end = now + 2h` on today's date, so within ~2h of midnight
the end time is earlier in the day than the start and the backend rightly rejects it.
Test-side date-math bug; fails only late in the evening.

**Related, not a dependency bump:** test-only packages (`httpx2`, `pytest`,
`pytest-asyncio`, `pytest-cov`) sit in `backend/requirements.txt`, which the Dockerfile
installs, so they ship in the production image. Moving them to `requirements-dev.txt` would
slim the image; README/CLAUDE.md setup steps would then need to install the dev file.

---

## Done — details worth keeping

**Python 3.14 everywhere (2026-12-17).** Docker uses `python:3.14-slim`; the local `venv/`
is now 3.14.11 too, installed per-user with uv (no sudo needed):
`uv python install 3.14.11 && uv venv --python 3.14.11 --seed venv && venv/bin/python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt`.
If uv says no download exists for a new patch release, run `uv self update` first — each uv
release carries its own list of Python builds.

**pysonar 1.7 → 1.11 (2026-12-17).** Dev tool only. The flags `scripts/sonar.sh` passes
(`--sonar-project-key`; host and token now come from the environment) are unchanged. Since 1.9 a
scan writes to `.scannerwork/` (now gitignored). Not verified against a live server — the
local SonarQube was down at upgrade time; run `SONAR_TOKEN=<token> bash scripts/sonar.sh` once to confirm.

**jsdom 31 + jest-dom 8 (2026-12-17).** jest-dom 8 only drops vitest < 5 support, so it
must follow the vitest upgrade. jsdom 31 swaps its canvas backend (`@napi-rs/canvas`) and
its CSS engine; neither matters today (no canvas, no `toBeVisible`/`toHaveStyle`), but
a future test relying on computed styles runs on the new engine. jsdom 30+ needs Node
`^22.22.2 || ^24.15.0 || >=26` (CLAUDE.md updated). jsdom 31.1 added a native
`window.matchMedia()`, so a test no longer needs to stub it.

**vitest 5 + @vitest/coverage-v8 5 (2026-12-17).** Keep the two on the exact same
version (coverage-v8 peer-pins vitest). Behavior changes to keep in mind when writing tests:
`clearMocks` is on by default (call history resets before each test, implementations stay),
`vi.mock`/`vi.hoisted` must be at a file's top level (nested calls now throw), and an
unawaited `expect(...).resolves/rejects` fails the test. None of these patterns existed
here, so no test changed. Reports now go to `.vitest/`; coverage still goes to
`frontend/coverage/` — both are gitignored.

**i18next 27 + react-i18next 18 (2026-12-17).** Both need Node 22+ (CLAUDE.md updated;
the Docker image doesn't build the frontend). Most 27.0 default changes were already
overridden here: `fallbackLng: 'en'`, `escapeValue: false`, canonical tags, and the parity
test forbids empty values (27 treats `''` as missing). `translateApiError` relies on
`t(key, { defaultValue: '' })` returning `''` for an unknown code — 27 keeps that
explicitly. react-i18next 18's `Trans` always decodes HTML entities; its one use
(`session.cutoffNote`, a time value) is unaffected.

**httpx → httpx2 2.18.1 (2026-12-17).** Nothing imports httpx directly; only
`fastapi.testclient` (starlette's `TestClient`) uses it, and starlette picks `httpx2`
automatically when it is installed, falling back to `httpx` with a deprecation warning.
`httpx` is removed from the requirements entirely — when upgrading an existing venv,
`pip uninstall httpx httpcore` so the tests can't fall back to it unnoticed. The backend
suite now runs clean under `pytest -W error`.

**SQLAlchemy 2.0 → 2.1.10 (2026-12-17).** The app is Core-only on SQLite, so the ORM,
PostgreSQL, MSSQL and Oracle changes don't apply, and none of the changed Core APIs
(`params()`, `filter_by()`, `cast()` of float literals, async engines) are used. Two things
to know: greenlet is no longer installed by default (fine — no async engine); and the
database part of a URL is now percent-decoded, so a `DATABASE_PATH` containing `%` would
open a different file than under 2.0 (`db.py` and `migrations/env.py` build
`sqlite:///{DATABASE_PATH}` by string). Verified with SQLAlchemy warnings as errors, fresh
and existing-database `alembic upgrade head` + `alembic check`, and the image serving a
copy of real data.

**FastAPI 0.140 → 0.168.1 (2026-12-17).** The only breaking change that touches this app
is 0.151 (JSON `null` is now distinguished from an omitted field). `UpdateMenuRequest`
relies on `model_fields_set` (omitted `pizzeria_url` = keep, `null` = clear) and
`language: null` means "follow the browser" — both covered by tests. No forms, file
uploads, `root_path` or OpenTelemetry in use, so the other breaking changes in range don't
apply. FastAPI now pulls in `opentelemetry-api`; it is installed but inert.

**starlette is pinned explicitly (2026-12-17).** FastAPI only sets a floor for it, so
without the pin an existing venv can sit on an old, vulnerable starlette indefinitely
(1.2.0 had two advisories, fixed in 1.3.1). Bump it with FastAPI.

**PyJWT 2.15.1, react-router-dom 7.18.8 (2026-12-17).** Security fixes. `package.json`
floors were raised to the installed versions so a fresh install can't resolve back to a
vulnerable release — keep doing that after `npm update`.

**bcrypt 5 (2026-07-26).** Passwords over 72 bytes now raise `ValueError` instead of
being silently truncated. `backend/utils.py` and `scripts/create_admin.py` clamp to
`plain.encode()[:72]` to keep the old behavior; regression tests in `test_admin.py` and
`test_cpo.py` cover it.
*Superseded 2026-12-19:* new hashes are Argon2id; the clamp now only lives in the bcrypt
branch of `utils.verify_password`, for hashes made before the move.

**pytest 9 + pytest-asyncio 1.x (2026-07-26).** `backend/pytest.ini` sets
`asyncio_mode = auto` and `asyncio_default_fixture_loop_scope = function`.

**React 19 (2026-07-26).** `defaultProps` replaced by default parameters
(`PrivateRoute.jsx`, `StatCards.jsx`). `prop-types` is still used in 9 files; React 19
no longer runs those checks — removing it is optional cleanup.

**Vite 8 + vitest 4 + plugin-react 6 (2026-07-26).** plugin-react 6 needs `vite ^8` and
uses Oxc instead of Babel. jest-dom 7 needs `@testing-library/dom` as an explicit
devDependency and `import '@testing-library/jest-dom/vitest'` in `src/test/setup.js`.
Playwright bumps need `npx playwright install chromium` afterwards.
