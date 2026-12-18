"""
Per-account limit on failed password checks (login_guard.py).

The per-IP limit is lifted in these tests so the account limit is what stops
the attempts — as it would for an attacker spread over many addresses.
"""
import pytest

import login_guard
from routers import auth
from tests.conftest import ADMIN_PASSWORD, CPO_PASSWORD

WRONG = "definitely-not-it"  # NOSONAR


@pytest.fixture(autouse=True)
def no_ip_limit(monkeypatch):
    monkeypatch.setattr(auth, "_LOGIN_MAX_ATTEMPTS", 10_000)


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def _fail(client, username, times=login_guard.MAX_FAILURES):
    for _ in range(times):
        assert _login(client, username, WRONG).status_code == 401


def test_account_is_locked_after_too_many_failures(client, seeded_config):
    _fail(client, "john")
    r = _login(client, "john", WRONG)
    assert r.status_code == 429
    assert r.json()["code"] == "too_many_logins"


def test_locked_account_refuses_the_right_password_too(client, seeded_config):
    """Otherwise the limit would not slow guessing at all."""
    _fail(client, "john")
    assert _login(client, "john", CPO_PASSWORD).status_code == 429


def test_lock_is_per_account(client, seeded_config):
    _fail(client, "john")
    assert _login(client, "admin", ADMIN_PASSWORD).status_code == 200


def test_unknown_username_is_limited_like_a_real_one(client, seeded_config):
    """Same answers either way, so the limit does not reveal which names exist."""
    _fail(client, "nobody")
    r = _login(client, "nobody", WRONG)
    assert r.status_code == 429
    assert r.json()["code"] == "too_many_logins"


def test_username_case_does_not_give_extra_attempts(client, seeded_config):
    _fail(client, "JOHN", times=login_guard.MAX_FAILURES // 2)
    _fail(client, "John", times=login_guard.MAX_FAILURES - login_guard.MAX_FAILURES // 2)
    assert _login(client, "john", CPO_PASSWORD).status_code == 429


def test_successful_login_clears_the_count(client, seeded_config):
    _fail(client, "john", times=login_guard.MAX_FAILURES - 1)
    assert _login(client, "john", CPO_PASSWORD).status_code == 200
    _fail(client, "john", times=login_guard.MAX_FAILURES - 1)
    assert _login(client, "john", CPO_PASSWORD).status_code == 200


def test_lock_lifts_when_the_window_has_passed(client, seeded_config, monkeypatch):
    _fail(client, "john")
    assert _login(client, "john", CPO_PASSWORD).status_code == 429

    later = login_guard.time.monotonic() + login_guard.WINDOW_SECONDS + 1
    monkeypatch.setattr(login_guard.time, "monotonic", lambda: later)
    assert _login(client, "john", CPO_PASSWORD).status_code == 200


def test_admin_reset_lifts_the_lock(client, seeded_config, admin_headers):
    _fail(client, "john")
    r = client.post(
        f"/api/admin/cpos/{seeded_config['cpo_id']}/reset-password",
        json={"new_password": "harbor-kettle-4711"},  # NOSONAR
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert _login(client, "john", "harbor-kettle-4711").status_code == 200  # NOSONAR


def test_wrong_own_password_on_peer_reset_counts_against_the_account(
    client, seeded_config, second_team_member, cpo_headers
):
    """A stolen session must not be able to guess the password through the
    confirmation prompt without limit."""
    url = f"/api/cpo/team-members/{second_team_member.id}/reset-password"
    body = {"current_password": WRONG, "new_password": "harbor-kettle-4711"}  # NOSONAR
    for _ in range(login_guard.MAX_FAILURES):
        assert client.post(url, json=body, headers=cpo_headers).status_code == 401

    assert client.post(url, json=body, headers=cpo_headers).status_code == 429
    body["current_password"] = CPO_PASSWORD
    assert client.post(url, json=body, headers=cpo_headers).status_code == 429
    assert _login(client, "john", CPO_PASSWORD).status_code == 429


def test_wrong_current_password_on_change_password_counts(client, seeded_config, cpo_headers):
    body = {"current_password": WRONG, "new_password": "harbor-kettle-4711"}  # NOSONAR
    for _ in range(login_guard.MAX_FAILURES):
        r = client.post("/api/cpo/change-password", json=body, headers=cpo_headers)
        assert r.status_code == 401
    r = client.post("/api/cpo/change-password", json=body, headers=cpo_headers)
    assert r.status_code == 429


def test_wrong_current_password_on_admin_change_password_counts(
    client, seeded_config, admin_headers
):
    body = {"current_password": WRONG, "new_password": "harbor-kettle-4711"}  # NOSONAR
    for _ in range(login_guard.MAX_FAILURES):
        r = client.post("/api/admin/change-password", json=body, headers=admin_headers)
        assert r.status_code == 401
    r = client.post("/api/admin/change-password", json=body, headers=admin_headers)
    assert r.status_code == 429
