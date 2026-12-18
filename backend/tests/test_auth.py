"""
Tests for POST /api/auth/login and /api/auth/logout,
plus security.py helpers (token creation / decoding / dependencies).
"""
import pytest
from datetime import datetime, timezone

from fastapi.testclient import TestClient

import storage
import config as cfg_module
import security
from main import app
from models import AdminRecord, ConfigFile, CPORecord, TeamRecord
from security import create_token, get_current_user, require_admin, require_cpo
from utils import generate_link, hash_password, new_id


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

ADMIN_PASSWORD = "adminpass"  # NOSONAR
CPO_PASSWORD = "cpopass99"    # NOSONAR


@pytest.fixture(autouse=True)
def isolated_config(tmp_storage):
    admin = AdminRecord(
        id=1,
        username="admin",
        password_hash=hash_password(ADMIN_PASSWORD),
        created_at=datetime.now(tz=timezone.utc),
    )
    team_id = new_id()
    team = TeamRecord(
        id=team_id,
        team_name="Engineering",
        unique_link=generate_link(),
        created_at=datetime.now(tz=timezone.utc),
    )
    cpo = CPORecord(
        id=new_id(),
        team_id=team_id,
        username="john",
        email="john@example.com",
        password_hash=hash_password(CPO_PASSWORD),
        created_at=datetime.now(tz=timezone.utc),
    )
    cfg = ConfigFile(admins=[admin], cpos=[cpo], teams=[team])
    storage.save_config(cfg)
    return {"admin": admin, "cpo": cpo, "team": team}


@pytest.fixture()
def client():
    return TestClient(app)


# ---------------------------------------------------------------------------
# Login — admin
# ---------------------------------------------------------------------------

def test_admin_login_success(client, isolated_config):
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "admin"
    assert "token" not in body   # the JWT travels only in the httpOnly cookie
    assert body["expires_in"] == 1209600


def test_admin_login_wrong_password(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})  # NOSONAR
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Login — CPO
# ---------------------------------------------------------------------------

def test_cpo_login_success(client):
    r = client.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "cpo"
    assert "token" not in body   # the JWT travels only in the httpOnly cookie


def test_cpo_login_wrong_password(client):
    r = client.post("/api/auth/login", json={"username": "john", "password": "wrong"})  # NOSONAR
    assert r.status_code == 401


def test_unknown_user_login(client):
    r = client.post("/api/auth/login", json={"username": "nobody", "password": "x"})  # NOSONAR
    assert r.status_code == 401


def test_login_rate_limit(client):
    """Fifth wrong attempt succeeds (401); sixth is blocked (429)."""
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "john", "password": "wrong"})  # NOSONAR
    r = client.post("/api/auth/login", json={"username": "john", "password": "wrong"})  # NOSONAR
    assert r.status_code == 429


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------

def test_logout(client):
    r = client.post("/api/auth/logout")
    assert r.status_code == 200
    assert r.json()["message"] == "Logged out"


# ---------------------------------------------------------------------------
# Token round-trip
# ---------------------------------------------------------------------------

def test_create_and_decode_admin_token():
    token = create_token("1", "admin", version=0)
    import jwt
    payload = jwt.decode(token, cfg_module.JWT_SECRET, algorithms=[cfg_module.JWT_ALGORITHM])
    assert payload["sub"] == "1"
    assert payload["role"] == "admin"
    assert payload["ver"] == 0


def test_create_and_decode_cpo_token(isolated_config):
    cpo_id = isolated_config["cpo"].id
    token = create_token(cpo_id, "cpo", version=0)
    import jwt
    payload = jwt.decode(token, cfg_module.JWT_SECRET, algorithms=[cfg_module.JWT_ALGORITHM])
    assert payload["sub"] == cpo_id
    assert payload["role"] == "cpo"
    assert payload["ver"] == 0


# ---------------------------------------------------------------------------
# Protected dependency behaviour
# ---------------------------------------------------------------------------

from fastapi import FastAPI
from fastapi.testclient import TestClient as TC
from typing import Annotated
from security import CurrentUser

_test_app = FastAPI()


@_test_app.get("/admin-only")
def admin_only(user: Annotated[CurrentUser, __import__("fastapi").Depends(require_admin)]):
    return {"user_id": user.user_id}


@_test_app.get("/cpo-only")
def cpo_only(user: Annotated[CurrentUser, __import__("fastapi").Depends(require_cpo)]):
    return {"user_id": user.user_id}


@pytest.fixture()
def guarded():
    return TC(_test_app)


def test_admin_token_accesses_admin_route(guarded):
    token = create_token("1", "admin", version=0)
    r = guarded.get("/admin-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["user_id"] == "1"


def test_legacy_admin_token_rejected(guarded):
    """Pre-multi-admin tokens carried sub=\"admin\" — they must 401, not 500."""
    token = create_token("admin", "admin")
    r = guarded.get("/admin-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_admin_token_stale_version_rejected(guarded):
    token = create_token("1", "admin", version=99)
    r = guarded.get("/admin-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_admin_token_unknown_id_rejected(guarded):
    token = create_token("999", "admin", version=0)
    r = guarded.get("/admin-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_cpo_token_denied_on_admin_route(guarded):
    token = create_token("cpo-123", "cpo")
    r = guarded.get("/admin-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


def test_admin_token_denied_on_cpo_route(guarded):
    token = create_token("1", "admin", version=0)
    r = guarded.get("/cpo-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


def test_cpo_token_accesses_cpo_route(guarded, isolated_config):
    cpo_id = isolated_config["cpo"].id
    token = create_token(cpo_id, "cpo", version=0)
    r = guarded.get("/cpo-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_no_token_rejected(guarded):
    r = guarded.get("/admin-only")
    assert r.status_code == 401  # HTTPBearer returns 401 when header missing (FastAPI >= 0.116)


def test_invalid_token_rejected(guarded):
    r = guarded.get("/admin-only", headers={"Authorization": "Bearer not.a.token"})
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Cookie-based auth
# ---------------------------------------------------------------------------

def _https_client():
    # base_url must be https so the cookie jar sends the Secure auth cookie
    return TestClient(app, base_url="https://testserver")


def test_login_sets_httponly_cookie(client, isolated_config):
    r = client.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert r.status_code == 200
    set_cookie = r.headers.get("set-cookie", "").lower()
    assert "cpo_token=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "secure" in set_cookie


def test_cookie_authenticates_cpo_route(isolated_config):
    c = _https_client()
    r = c.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert r.status_code == 200
    # No Authorization header — auth must ride on the cookie
    r2 = c.get("/api/cpo/me")
    assert r2.status_code == 200
    assert r2.json()["username"] == "john"


def test_bearer_header_takes_precedence_over_cookie(isolated_config):
    c = _https_client()
    c.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    r = c.get("/api/cpo/me", headers={"Authorization": "Bearer not.a.token"})
    assert r.status_code == 401


def test_logout_clears_cookie(isolated_config):
    c = _https_client()
    c.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert c.get("/api/cpo/me").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/cpo/me").status_code == 401
