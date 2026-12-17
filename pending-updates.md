# Pending dependency updates

These updates require code changes and should be done in dedicated sessions.
Safe/patch updates were applied on 2026-05-29 (FastAPI, uvicorn, pydantic, PyJWT, python-multipart, jsdom).

---

## 1. bcrypt 4.2.1 → 5.0.0 — DONE (2026-07-26)

**Correction:** the "bytes → str" API-change claim previously here was wrong — verified
by installing bcrypt 5.0.0 in an isolated venv; `hashpw`/`checkpw` still take/return
`bytes`. The actual breaking change: passwords over 72 bytes now raise `ValueError`
instead of being silently truncated. The bcrypt calls also weren't in
`backend/services/admin_service.py` — they're in `backend/utils.py` and
`scripts/create_admin.py`.

**Fix applied:** `hash_password`/`verify_password` in `backend/utils.py` and
`hash_password` in `scripts/create_admin.py` now clamp to `plain.encode()[:72]` before
calling bcrypt, preserving the old truncation behavior instead of trading it for a 500.
Regression tests added in `backend/tests/test_admin.py`
(`test_create_cpo_password_over_72_bytes`) and `backend/tests/test_cpo.py`
(`test_change_password_over_72_bytes`) covering a >72-byte password through creation,
change, and subsequent login.

---

## 2. pytest 8.3.4 → 9.1.1  +  pytest-asyncio 0.24.0 → 1.4.0 — DONE (2026-07-26)

**Correction:** `backend/pytest.ini` already had `asyncio_mode = auto` before this bump
(not something newly required), and the suite has no `event_loop` fixture or explicit
`scope=` on async fixtures, so the fixture-scoping tightening in pytest-asyncio 1.x
didn't require any test changes.

**Change applied:** bumped both packages; added
`asyncio_default_fixture_loop_scope = function` to `backend/pytest.ini` to silence
pytest-asyncio 1.4.0's forward-looking deprecation warning about that setting being
unset. Full suite passes unchanged (365 → 367 after the bcrypt regression tests above).

---

## 3. React 18 → 19  +  @types/react 18 → 19  +  @types/react-dom 18 → 19 — DONE (2026-07-26)

**Correction:** this section only named `PrivateRoute.jsx` for the `defaultProps` fix —
`StatCards.jsx` (`StatCard.defaultProps = { mono: false }`) had the identical issue and
was missing from this list. Both were falsy-guarded (`role: null` vs `undefined`,
`mono: false` vs `undefined` — behaviorally identical), so the React 19 silent-ignore of
`defaultProps` was inert either way, just noisy under React 18.3's existing deprecation
warning. `frontend/src/main.jsx` already used `ReactDOM.createRoot`, so the
`ReactDOM.render` removal in 19 didn't apply.

**Fix applied:** converted both `PrivateRoute.jsx` and `StatCards.jsx` from
`Component.defaultProps = {...}` to ES6 default params. Left the 9 files' `prop-types`
usage as-is — React no longer invokes those checks under 19, but the library still works
standalone; removing it is unrelated cleanup, not required for the upgrade. The single
`act()` + `vi.advanceTimersByTimeAsync` test (`TeamOrderPage.test.jsx:363`, the riskiest
spot per the fake-timers/act() combination) passed cleanly, both in isolation and in the
full suite (218/218).

---

## 4. react-router-dom 6 → 7 — DONE (2026-07-26)

**Correction:** the "smoke-test all 6 routes" list here was stale — `App.jsx` actually
defines 10 route entries (including `/dashboard/settings` and `/dashboard/stats`, added
after this doc was written), and `/dashboard/pizzas` is a redirect, not a page.

**Fix applied:** added `future={{ v7_startTransition: true, v7_relativeSplatPath: true }}`
to `<BrowserRouter>` (`App.jsx`) then bumped the package. Full suite green (218/218), dev
server and the Playwright E2E suite both confirmed routing works end-to-end.

**Note for later:** `react-router-dom` has no v8 release — npm shows it capped at 7.18.1
while the underlying `react-router` package it now just re-exports is already at 8.3.0.
This looks like `react-router-dom` is headed for deprecation as a compat shim; a future
session may need to do a mechanical import rename (`react-router-dom` → `react-router`,
~17 files) if/when a v8 that drops the shim actually matters. Separately: `npm audit`
flags `react-router`/`react-router-dom` "high" for GHSA-qwww-vcr4-c8h2 — verified this
only affects the unstable RSC APIs (React Server Components + data-router actions), which
this app doesn't use anywhere (declarative `<BrowserRouter>`/`<Routes>`/`<Route>` only, no
`createBrowserRouter`, no loaders/actions). Not exploitable here; there's no patched
release in the 7.x line regardless (fix landed in `react-router@8.3.0` only).

---

## 5. Vite 6 → 8  +  vitest 2 → 4  +  @vitejs/plugin-react 4 → 6 — DONE (2026-07-26)

**Correction:** no `require()` calls existed anywhere in `frontend/` before this upgrade
(confirmed) — the pre-check passed cleanly. Also found and fixed in passing: the
`test:coverage` script (`vitest run --coverage`) had never had its provider installed —
added `@vitest/coverage-v8@4.1.10`, pinned to the exact vitest version its peer range
requires.

**Fix applied:** bumped `vitest` → 4.1.10 first (decoupled from Vite, its peer range
covers `^6||^7||^8`), then `vite` → 8.1.5 and `@vitejs/plugin-react` → 6.0.4 together
(plugin-react 6 requires `vite ^8.0.0` and drops Babel entirely for Oxc — no Babel config
existed here, nothing to port). No config changes were needed in `vite.config.js` — none
of the renamed/removed options (`build.rollupOptions`, `coverage.all`, `workspace`, etc.)
were in use. `npm run build` produced the same `../backend/dist` output; the Playwright
E2E suite (16/17, one skipped, one pre-existing time-of-day-dependent flake unrelated to
this upgrade — see below) confirmed the built bundle works end-to-end against a live
backend.

**Also bumped alongside (test tooling batch):** `@testing-library/jest-dom` 6→7 (added
`@testing-library/dom` as an explicit devDependency for its new required peer; switched
`src/test/setup.js` to `import '@testing-library/jest-dom/vitest'`) and `@playwright/test`
1.60→1.62 (no breaking changes in range; required a browser binary re-download via
`npx playwright install chromium`, revision bump 1223→1234).

**Unrelated flaky test found during E2E verification:** `e2e/ordering.spec.js` Scenario 8
("submitting past end_time shows error; valid times redirect to dashboard") computes its
"valid future times" as `start = now`, `end = now + 2h` but reuses today's date string for
both — within ~2 hours of midnight this produces an end time earlier in the day than the
start time (e.g. start 22:02, end 00:02 "today"), which the backend correctly rejects as
invalid, so the test times out waiting for a redirect that legitimately shouldn't happen.
Pre-existing date-math bug in the test, unrelated to any dependency version — not fixed
here (out of scope for a dependency upgrade), but worth a follow-up fix.

---

## 6. Python 3.12 (local) / 3.13 (Docker) → 3.14 everywhere — PARTIALLY DONE (2026-07-26)

**Correction:** the note that CLAUDE.md's "Python 3.14" was a documentation error was
wrong — 3.14 was the intended target all along (confirmed with the user); it was the
Dockerfile and README/spec/design.md that were stale at 3.13.

**Done:** `Dockerfile` (both `FROM` lines and both `python3.13` path segments in the
`COPY --from=builder` lines), `README.md`, and `spec/design.md` now all say 3.14/
`python:3.14-slim`, consistent with CLAUDE.md, spec/specification.md, and
design/README.md. `docker build` succeeds against the 3.14 base images.

**Still open:** the local venv is still 3.12.3. This machine has no Python 3.14 package
(no deadsnakes/equivalent apt source), no pyenv, and no passwordless sudo, so it couldn't
be installed non-interactively. To finish:
1. Install Python 3.14 locally (pyenv, or add a source with a 3.14 package, then
   `sudo apt install python3.14-venv` or equivalent)
2. Recreate the venv: `python3.14 -m venv venv && pip install -r backend/requirements.txt -r backend/requirements-dev.txt`
3. Run the full test suite to confirm parity with the Docker image

---

## 7. Security + patch/minor sweep — DONE (2026-12-17)

**Security fixes:**
- `PyJWT` 2.13.0 → 2.15.1: 15 advisories (fixed in 2.14.0/2.15.0). Most target JWK/PEM
  handling, which the app does not use, but the RecursionError DoS ones hit plain
  `jwt.decode()` (`backend/security.py`) on every authenticated request.
- `starlette` now pinned explicitly at 1.10.0 in `backend/requirements.txt`. FastAPI 0.140
  only sets a floor (`>=0.46.0`), so the local venv had sat on 1.2.0 with two advisories
  (fixed in 1.3.0/1.3.1) — including `request.form()` limits being ignored.
- `react-router-dom` 7.18.1 → 7.18.8: **corrects the note in §4** — a patched 7.x release
  now exists and clears all seven react-router advisories; `npm audit` is at 0.
- `npm audit fix` cleared the dev/build-only advisories (vite/launch-editor, vitest mocker,
  undici, nanoid, source-map-js, semver).

**Patch/minor bumps:** backend uvicorn 0.58.0, pydantic 2.14.4, bcrypt 5.1.0,
python-multipart 0.0.34, alembic 1.20.1, pytest 9.2.0, pytest-asyncio 1.5.0. Frontend
`npm update` within the existing caret ranges (react 19.3.1, vite 8.4.4, plugin-react
6.3.1, vitest 4.1.12, i18next 26.7.2, react-i18next 17.1.13, Playwright 1.66 — browser
re-download needed, revision 1259), and every `package.json` floor raised to the installed
version so a fresh install cannot resolve back to a vulnerable release.

**Verified:** pytest 547/547, Vitest 341/341, `npm run build`, Playwright 24 passed /
1 skipped (SSE scenario, skipped as before).

**New warnings to clean up later (not failures):**
- `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated;
  install httpx2 instead` — the test client will need `httpx2` before a future starlette
  drops httpx support. Ties into the httpx item below.
- `PytestRemovedIn10Warning` from anyio's pytest plugin importing `CallSpec2` — upstream
  (anyio), goes away with a newer anyio; harmless until pytest 10.

---

## 8. FastAPI 0.140.0 → 0.168.1 — DONE (2026-12-17)

The breaking changes in range (0.143–0.162) were reviewed against the code:
- 0.147/0.149/0.150/0.162 (form fields, empty form scalars, file inputs) and 0.155
  (`**extra` request params): no `Form`/`File`/`UploadFile` anywhere in the backend — n/a.
- 0.146 (`root_path` deprecated) and 0.143 (OpenTelemetry exporter now opt-in): neither
  used. FastAPI now depends on `opentelemetry-api`, which is installed but inert.
- 0.151 (JSON `null` distinguished from an omitted body value): the one that matters here.
  `UpdateMenuRequest` relies on `model_fields_set` (omitted `pizzeria_url` = keep, `null` =
  clear), and `language: null` means "follow the browser". Existing tests cover all of these
  (`test_update_menu_url_omitted_keeps_value`, `test_update_menu_url_null_clears`, the
  `language: None` PATCH tests, `test_import_clears_pizzeria_url`) and still pass.
- 0.162.6 dropped Python 3.10 — irrelevant (3.12 local, 3.14 in Docker).

**Verified:** pytest 547/547 (no new warnings), Playwright 24 passed / 1 skipped, and a
`docker build` on `python:3.14-slim` (3.14.11) starts cleanly and serves the SPA, 404s and
401s as expected.

---

## 9. Remaining major / risky upgrades — OPEN (as of 2026-12-17)

Each wants its own session with the full test suites.

| Package | Current | Latest | Notes |
|---|---|---|---|
| SQLAlchemy | 2.0.51 | 2.1.10 | 2.1 has behavior changes; review `storage.py` and the Alembic migrations |
| httpx | 0.28.1 | 0.29.0 | Test-only; decide together with the starlette `httpx2` deprecation above |
| i18next + react-i18next | 26 / 17 | 27 / 18 | Upgrade as a pair; touches `frontend/src/i18n/` |
| vitest + @vitest/coverage-v8 | 4.1.12 | 5.1.2 | Keep the two at the same version |
| jsdom | 29.1.1 | 31.3.0 | Vitest test environment |
| @testing-library/jest-dom | 7.0.1 | 8.0.0 | |
| pysonar (dev) | 1.7.0.5143 | 1.11.0.6012 | Dev tool only |

Python 3.14 in the local venv (§6) is still open as well.
