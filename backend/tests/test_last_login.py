"""The last successful sign-in: recorded at login, shown to admins only,
and one log line per attempt."""
import logging
from datetime import datetime, timedelta, timezone

import storage
from tests.conftest import ADMIN_PASSWORD, CPO_PASSWORD


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def _cpo(seeded_config):
    return next(c for c in storage.load_config().cpos if c.id == seeded_config["cpo_id"])


def _admin():
    return next(a for a in storage.load_config().admins if a.username == "admin")


def _is_recent(moment: datetime) -> bool:
    return abs(datetime.now(tz=timezone.utc) - moment) < timedelta(minutes=1)


def test_an_account_that_never_signed_in_has_no_last_login(client, seeded_config, admin_headers):
    assert _cpo(seeded_config).last_login_at is None
    teams = client.get("/api/admin/cpos", headers=admin_headers).json()
    assert all(m["last_login_at"] is None for t in teams for m in t["members"])
    admins = client.get("/api/admin/admins", headers=admin_headers).json()
    assert all(a["last_login_at"] is None for a in admins)


def test_a_cpo_login_is_recorded_and_listed_for_admins(client, seeded_config, admin_headers):
    before = _cpo(seeded_config)
    assert _login(client, "john", CPO_PASSWORD).status_code == 200

    after = _cpo(seeded_config)
    assert _is_recent(after.last_login_at)
    assert after.token_version == before.token_version

    teams = client.get("/api/admin/cpos", headers=admin_headers).json()
    member = next(m for t in teams for m in t["members"] if m["id"] == seeded_config["cpo_id"])
    assert datetime.fromisoformat(member["last_login_at"]) == after.last_login_at


def test_an_admin_login_is_recorded_and_listed(client, seeded_config, admin_headers):
    assert _login(client, "admin", ADMIN_PASSWORD).status_code == 200
    assert _is_recent(_admin().last_login_at)
    admins = client.get("/api/admin/admins", headers=admin_headers).json()
    listed = next(a for a in admins if a["username"] == "admin")
    assert datetime.fromisoformat(listed["last_login_at"]) == _admin().last_login_at


def test_a_failed_login_is_not_recorded(client, seeded_config):
    assert _login(client, "john", "wrong-password").status_code == 401
    assert _cpo(seeded_config).last_login_at is None


def test_teammates_do_not_see_last_logins(client, seeded_config, cpo_headers):
    assert _login(client, "john", CPO_PASSWORD).status_code == 200
    members = client.get("/api/cpo/team-members", headers=cpo_headers).json()
    assert members and all("last_login_at" not in m for m in members)
    assert "last_login_at" not in client.get("/api/cpo/me", headers=cpo_headers).json()


def test_joining_through_an_invite_counts_as_a_login(client, seeded_config, cpo_headers):
    token = client.post("/api/cpo/team-invites", headers=cpo_headers).json()["token"]
    r = client.post(
        f"/api/join/{token}",
        json={"username": "newbie", "email": "newbie@example.com", "password": "Join-Me-Please-42"},
    )
    assert r.status_code == 200
    newbie = next(c for c in storage.load_config().cpos if c.username == "newbie")
    assert _is_recent(newbie.last_login_at)


def test_every_attempt_leaves_a_log_line(client, seeded_config, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    _login(client, "john", "wrong-password")
    _login(client, "no-such-user", "whatever-123")
    _login(client, "john", CPO_PASSWORD)

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Login ")]
    assert lines == [
        "Login failed (invalid credentials): username='john' ip=testclient",
        "Login failed (invalid credentials): username='no-such-user' ip=testclient",
        "Login succeeded: role=cpo username='john' ip=testclient",
    ]
    assert "wrong-password" not in caplog.text and CPO_PASSWORD not in caplog.text


def test_a_blocked_attempt_is_logged_and_a_username_cannot_forge_lines(client, seeded_config, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    forged = "x\nLogin succeeded: role=admin"

    for _ in range(6):
        r = _login(client, forged, "wrong-password")
    assert r.status_code == 429

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Login ")]
    assert lines[-1].startswith("Login blocked (too many attempts): username=")
    assert all("\n" not in line for line in lines)
