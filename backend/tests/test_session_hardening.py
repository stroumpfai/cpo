"""
Session hardening: logout revokes the token on the server, the JWT secret
must be strong, the login response does not carry the JWT, and live dashboard
streams are capped per login and end when the login is signed out.
"""
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
import storage
from main import app
from models import SessionFile
from security import create_token, issue_sse_token
from services import cpo_service
from tests.conftest import ADMIN_PASSWORD, CPO_PASSWORD
from utils import new_id

BACKEND = Path(__file__).resolve().parent.parent


def _login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    token = r.cookies["cpo_token"]
    client.cookies.clear()   # the tests below authenticate explicitly
    return token


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Logout revokes the token on the server
# ---------------------------------------------------------------------------

def test_logout_makes_a_copied_cpo_token_useless(client, seeded_config):
    token = _login(client, "john", CPO_PASSWORD)
    assert client.get("/api/cpo/me", headers=_bearer(token)).status_code == 200

    assert client.post("/api/auth/logout", headers=_bearer(token)).status_code == 200

    assert client.get("/api/cpo/me", headers=_bearer(token)).status_code == 401


def test_logout_makes_a_copied_admin_token_useless(client, seeded_config):
    token = _login(client, "admin", ADMIN_PASSWORD)
    assert client.get("/api/admin/me", headers=_bearer(token)).status_code == 200

    client.post("/api/auth/logout", headers=_bearer(token))

    assert client.get("/api/admin/me", headers=_bearer(token)).status_code == 401


def test_logout_via_cookie_revokes_too(client, seeded_config):
    """The browser path: no Authorization header, only the auth cookie."""
    # https, so the client's cookie jar sends the Secure cookie back
    browser = TestClient(app, base_url="https://testserver")
    r = browser.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    token = r.cookies["cpo_token"]
    assert browser.get("/api/cpo/me").status_code == 200

    browser.post("/api/auth/logout")

    assert client.get("/api/cpo/me", headers=_bearer(token)).status_code == 401


def test_login_after_logout_works(client, seeded_config):
    client.post("/api/auth/logout", headers=_bearer(_login(client, "john", CPO_PASSWORD)))
    fresh = _login(client, "john", CPO_PASSWORD)
    assert client.get("/api/cpo/me", headers=_bearer(fresh)).status_code == 200


def test_replaying_an_old_token_cannot_sign_out_the_new_session(client, seeded_config):
    old = _login(client, "john", CPO_PASSWORD)
    client.post("/api/auth/logout", headers=_bearer(old))
    fresh = _login(client, "john", CPO_PASSWORD)

    client.post("/api/auth/logout", headers=_bearer(old))   # already revoked

    assert client.get("/api/cpo/me", headers=_bearer(fresh)).status_code == 200
    assert storage.load_config().cpos[0].token_version == 1


def test_logout_only_signs_out_its_own_account(client, seeded_config, second_team_member):
    john = _login(client, "john", CPO_PASSWORD)
    jane = _login(client, "jane", "teammate123")  # NOSONAR
    client.post("/api/auth/logout", headers=_bearer(john))
    assert client.get("/api/cpo/me", headers=_bearer(jane)).status_code == 200


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer not.a.token"},
    {"Authorization": f"Bearer {create_token('no-such-login', 'cpo')}"},
    {"Authorization": f"Bearer {create_token('not-a-number', 'admin')}"},
])
def test_logout_without_a_usable_token_still_answers_200(client, seeded_config, headers):
    r = client.post("/api/auth/logout", headers=headers)
    assert r.status_code == 200
    cfg = storage.load_config()
    assert cfg.cpos[0].token_version == 0
    assert cfg.admins[0].token_version == 0


# ---------------------------------------------------------------------------
# JWT_SECRET strength
# ---------------------------------------------------------------------------

def _import_config(secret):
    env = {**os.environ, "JWT_SECRET": secret}
    return subprocess.run(
        [sys.executable, "-c", "import config"],
        cwd=BACKEND, env=env, capture_output=True, text=True,
    )


@pytest.mark.parametrize("secret", [
    "short",
    "x" * (config.JWT_SECRET_MIN_LENGTH - 1),
    "change-me-to-a-long-random-secret",       # the README placeholder
    "CHANGE-ME-" + "x" * 40,
])
def test_weak_jwt_secret_refuses_to_start(secret):
    result = _import_config(secret)
    assert result.returncode != 0
    assert "JWT_SECRET is too weak" in result.stderr


def test_strong_jwt_secret_starts():
    assert _import_config("a" * config.JWT_SECRET_MIN_LENGTH).returncode == 0


# ---------------------------------------------------------------------------
# The login response does not carry the JWT
# ---------------------------------------------------------------------------

def test_login_body_has_no_token_but_the_cookie_does(client, seeded_config):
    r = client.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert set(r.json()) == {"role", "expires_in"}
    assert r.cookies["cpo_token"] not in r.text
    assert "httponly" in r.headers["set-cookie"].lower()


# ---------------------------------------------------------------------------
# Live dashboard streams
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def no_open_streams():
    cpo_service._open_streams.clear()
    yield
    cpo_service._open_streams.clear()


def _session(seeded_config, *, closed):
    day = date(2020, 1, 1) if closed else date.today() + timedelta(days=365)
    session = SessionFile(
        id=new_id(), team_id=seeded_config["team_id"], team_name="Engineering",
        session_date=day, start_time="11:00", end_time="12:00",
        grace_period_minutes=2, created_at=datetime.now(tz=timezone.utc),
    )
    storage.save_session(session)
    return session


def test_stream_is_refused_at_the_per_login_limit(client, seeded_config, cpo_headers):
    session = _session(seeded_config, closed=True)
    cpo_service._open_streams[seeded_config["cpo_id"]] = config.SSE_MAX_STREAMS_PER_LOGIN

    r = client.get(f"/api/cpo/sessions/{session.id}/summary/sse", headers=cpo_headers)

    assert r.status_code == 429
    assert r.json()["code"] == "too_many_streams"


def test_stream_limit_is_per_login(
    client, seeded_config, second_team_member, second_team_member_headers
):
    session = _session(seeded_config, closed=True)
    cpo_service._open_streams[seeded_config["cpo_id"]] = config.SSE_MAX_STREAMS_PER_LOGIN
    r = client.get(
        f"/api/cpo/sessions/{session.id}/summary/sse", headers=second_team_member_headers
    )
    assert r.status_code == 200


def test_finished_stream_gives_its_slot_back(client, seeded_config, cpo_headers):
    session = _session(seeded_config, closed=True)
    for _ in range(config.SSE_MAX_STREAMS_PER_LOGIN + 2):
        r = client.get(f"/api/cpo/sessions/{session.id}/summary/sse", headers=cpo_headers)
        assert r.status_code == 200
    assert cpo_service._open_streams == {}


@pytest.mark.asyncio
async def test_open_stream_holds_a_slot_until_it_is_closed(seeded_config):
    session = _session(seeded_config, closed=False)
    cpo_id = seeded_config["cpo_id"]
    stream = cpo_service.session_sse_events(
        seeded_config["team_id"], session.id, cpo_id=cpo_id, token_version=0
    )
    assert "event: update" in await anext(stream)
    assert cpo_service._open_streams == {cpo_id: 1}

    await stream.aclose()   # the browser went away

    assert cpo_service._open_streams == {}


@pytest.mark.asyncio
async def test_stream_started_past_the_limit_ends_at_once(seeded_config):
    session = _session(seeded_config, closed=False)
    cpo_id = seeded_config["cpo_id"]
    cpo_service._open_streams[cpo_id] = config.SSE_MAX_STREAMS_PER_LOGIN
    events = [e async for e in cpo_service.session_sse_events(
        seeded_config["team_id"], session.id, cpo_id=cpo_id, token_version=0
    )]
    assert len(events) == 1 and "too many streams" in events[0]
    assert cpo_service._open_streams == {cpo_id: config.SSE_MAX_STREAMS_PER_LOGIN}


async def _no_sleep(_seconds):
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("sign_out", ["logout", "removed"])
async def test_open_stream_ends_when_the_login_is_signed_out(
    monkeypatch, seeded_config, second_team_member, sign_out
):
    """An upcoming session never closes by itself — only the re-check ends it."""
    monkeypatch.setattr(cpo_service.asyncio, "sleep", _no_sleep)
    session = _session(seeded_config, closed=False)
    stream = cpo_service.session_sse_events(
        seeded_config["team_id"], session.id, cpo_id=second_team_member.id, token_version=0
    )
    assert "event: update" in await anext(stream)

    if sign_out == "logout":
        storage.revoke_tokens("cpo", second_team_member.id, 0)
    else:
        storage.delete_team_member(seeded_config["team_id"], second_team_member.id)

    rest = [e async for e in stream]
    assert len(rest) == 1 and "signed out" in rest[0]
    assert cpo_service._open_streams == {}


def test_one_time_stream_token_dies_with_the_session_that_asked_for_it(
    client, seeded_config, cpo_headers
):
    """It used to skip the token_version check for its 60 seconds of life."""
    session = _session(seeded_config, closed=True)
    r = client.post(f"/api/cpo/sessions/{session.id}/sse-token", headers=cpo_headers, json={})
    sse_token = r.json()["sse_token"]

    client.post("/api/auth/logout", headers=cpo_headers)

    r = client.get(f"/api/cpo/sessions/{session.id}/summary/sse?token={sse_token}")
    assert r.status_code == 401


def test_one_time_stream_token_still_opens_a_stream(client, seeded_config):
    session = _session(seeded_config, closed=True)
    sse_token = issue_sse_token(seeded_config["cpo_id"], 0)
    r = client.get(f"/api/cpo/sessions/{session.id}/summary/sse?token={sse_token}")
    assert r.status_code == 200
    assert "session_closed" in r.text
