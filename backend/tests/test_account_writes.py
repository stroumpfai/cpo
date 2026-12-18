"""
Account writes must touch only the rows they name.

Until December 2026 every account change loaded the whole config, changed one
record and wrote everything back, deleting whatever its snapshot did not
contain. Password hashing sat between the load and the write, so a request
could revert another request's password change or delete the team or login
another request had just created — across teams.

The tests below replay that interleaving deterministically: the "other
request" runs from inside the hash_password call of the request under test,
i.e. after it has read its snapshot and before it writes.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

import storage
from error_codes import AppError
from models import CPORecord, TeamRecord
from services import admin_service, cpo_service, team_service
from tests.conftest import ADMIN_PASSWORD, CPO_PASSWORD, SECOND_TEAM_MEMBER_PASSWORD
from utils import generate_link, hash_password, new_id, verify_password

NEW_PASSWORD = "harbor-kettle-4711"       # NOSONAR
OTHER_PASSWORD = "lantern-orchard-2209"   # NOSONAR


def _now():
    return datetime.now(tz=timezone.utc)


def _team_with_login(username: str) -> tuple[TeamRecord, CPORecord]:
    team = TeamRecord(
        id=new_id(), team_name=f"Team {username}", unique_link=generate_link(), created_at=_now()
    )
    cpo = CPORecord(
        id=new_id(),
        team_id=team.id,
        username=username,
        email=f"{username}@example.com",
        password_hash="x",
        created_at=_now(),
    )
    return team, cpo


@pytest.fixture()
def third_admin(seeded_config):
    return storage.insert_admin(
        username="admin3", password_hash="old-hash", created_at=_now().isoformat()
    )


class _OtherRequest:
    """What a concurrent request commits while the request under test hashes."""

    def __init__(self, jane_id: str, admin3_id: int):
        self.jane_id = jane_id
        self.admin3_id = admin3_id
        self.team, self.login = _team_with_login("bob")
        self.ran = False

    def run(self):
        self.ran = True
        storage.insert_team_with_cpo(self.team, self.login)
        storage.create_menu(self.team.id, "Lunch")
        storage.set_cpo_password(self.jane_id, "jane-new-hash")
        storage.set_admin_password(self.admin3_id, "admin3-new-hash")

    def assert_intact(self):
        assert self.ran, "the request under test never hashed a password"
        cfg = storage.load_config()
        assert self.team.id in [t.id for t in cfg.teams]
        assert self.login.id in [c.id for c in cfg.cpos]
        assert [m.name for m in storage.list_menus(self.team.id)] == ["Lunch"]
        jane = next(c for c in cfg.cpos if c.id == self.jane_id)
        assert (jane.password_hash, jane.token_version) == ("jane-new-hash", 1)
        admin3 = next(a for a in cfg.admins if a.id == self.admin3_id)
        assert (admin3.password_hash, admin3.token_version) == ("admin3-new-hash", 1)


def _run_during_hashing(monkeypatch, module, action):
    real = module.hash_password
    fired = []

    def hashing(password):
        if not fired:
            fired.append(True)
            action()
        return real(password)

    monkeypatch.setattr(module, "hash_password", hashing)


def _cpo_change_password(ctx):
    cpo_service.change_password(ctx["cpo_id"], CPO_PASSWORD, NEW_PASSWORD)


def _peer_reset(ctx):
    team_service.reset_teammate_password(
        ctx["team_id"], ctx["cpo_id"], NEW_PASSWORD,
        actor_cpo_id=ctx["cpo_id"], current_password=CPO_PASSWORD,
    )


def _redeem_invite(ctx):
    invite = team_service.create_invite(ctx["team_id"], ctx["cpo_id"])
    team_service.redeem_invite(invite.token, "carol", "carol@example.com", NEW_PASSWORD)


def _admin_create_team(ctx):
    admin_service.create_cpo("dave", "dave@example.com", "Team Dave", NEW_PASSWORD)


def _admin_reset_cpo(ctx):
    admin_service.reset_password(ctx["cpo_id"], NEW_PASSWORD)


def _admin_reset_admin(ctx):
    admin_service.reset_admin_password(1, ctx["second_admin_id"], NEW_PASSWORD)


def _admin_change_password(ctx):
    admin_service.change_admin_password(1, ADMIN_PASSWORD, NEW_PASSWORD)


def _admin_create_admin(ctx):
    admin_service.create_admin("admin4", NEW_PASSWORD)


@pytest.mark.parametrize(
    "module, request_under_test",
    [
        (cpo_service, _cpo_change_password),
        (team_service, _peer_reset),
        (team_service, _redeem_invite),
        (admin_service, _admin_create_team),
        (admin_service, _admin_reset_cpo),
        (admin_service, _admin_reset_admin),
        (admin_service, _admin_change_password),
        (admin_service, _admin_create_admin),
    ],
    ids=lambda v: getattr(v, "__name__", None),
)
def test_account_write_keeps_what_another_request_committed(
    monkeypatch, seeded_config, second_team_member, second_admin, third_admin,
    module, request_under_test,
):
    other = _OtherRequest(second_team_member.id, third_admin.id)
    _run_during_hashing(monkeypatch, module, other.run)

    request_under_test({
        "cpo_id": seeded_config["cpo_id"],
        "team_id": seeded_config["team_id"],
        "second_admin_id": second_admin.id,
    })

    other.assert_intact()


def test_no_request_code_uses_the_whole_config_write():
    """save_config stays for seeding tests; request code must not reach it."""
    backend = Path(__file__).resolve().parent.parent
    files = [backend / "main.py", backend / "security.py"]
    files += sorted((backend / "services").glob("*.py"))
    files += sorted((backend / "routers").glob("*.py"))
    offenders = [f.name for f in files if re.search(r"\bsave_config\b", f.read_text())]
    assert offenders == []


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------

def test_set_cpo_password_bumps_token_version_each_time(seeded_config):
    cpo_id = seeded_config["cpo_id"]
    assert storage.set_cpo_password(cpo_id, "h1").token_version == 1
    updated = storage.set_cpo_password(cpo_id, "h2")
    assert (updated.password_hash, updated.token_version) == ("h2", 2)


def test_set_cpo_password_unknown_id(seeded_config):
    assert storage.set_cpo_password("nope", "h1") is None


def test_set_cpo_password_is_scoped_to_the_team(seeded_config):
    team, login = _team_with_login("bob")
    storage.insert_team_with_cpo(team, login)
    assert storage.set_cpo_password(login.id, "h1", team_id=seeded_config["team_id"]) is None
    assert storage.set_cpo_password(login.id, "h1", team_id=team.id).password_hash == "h1"


def test_set_password_expected_hash_mismatch_changes_nothing(seeded_config):
    cpo_id = seeded_config["cpo_id"]
    assert storage.set_cpo_password(cpo_id, "h1", expected_hash="not-the-stored-one") is None
    assert storage.set_admin_password(1, "h1", expected_hash="not-the-stored-one") is None
    cfg = storage.load_config()
    assert cfg.cpos[0].token_version == 0
    assert cfg.admins[0].token_version == 0


def test_change_password_loses_to_a_reset_that_landed_first(monkeypatch, seeded_config):
    """The current password was verified against a hash that a reset replaced
    meanwhile: the change must not overwrite the reset."""
    cpo_id = seeded_config["cpo_id"]
    reset_hash = hash_password(OTHER_PASSWORD)
    _run_during_hashing(
        monkeypatch, cpo_service, lambda: storage.set_cpo_password(cpo_id, reset_hash)
    )

    with pytest.raises(AppError) as exc:
        cpo_service.change_password(cpo_id, CPO_PASSWORD, NEW_PASSWORD)

    assert exc.value.code == "current_password_incorrect"
    cpo = storage.load_config().cpos[0]
    assert verify_password(OTHER_PASSWORD, cpo.password_hash)
    assert cpo.token_version == 1


def test_admin_change_password_loses_to_a_reset_that_landed_first(monkeypatch, seeded_config):
    reset_hash = hash_password(OTHER_PASSWORD)
    _run_during_hashing(
        monkeypatch, admin_service, lambda: storage.set_admin_password(1, reset_hash)
    )

    with pytest.raises(AppError) as exc:
        admin_service.change_admin_password(1, ADMIN_PASSWORD, NEW_PASSWORD)

    assert exc.value.code == "current_password_incorrect"
    admin = storage.load_config().admins[0]
    assert verify_password(OTHER_PASSWORD, admin.password_hash)
    assert admin.token_version == 1


# ---------------------------------------------------------------------------
# Creating and removing logins
# ---------------------------------------------------------------------------

def test_insert_team_with_cpo_is_all_or_nothing(seeded_config):
    team, login = _team_with_login("john")  # username taken by the seeded CPO
    login.email = "another-john@example.com"
    with pytest.raises(storage.AccountConflict) as exc:
        storage.insert_team_with_cpo(team, login)
    assert exc.value.field == "username"
    assert team.id not in [t.id for t in storage.load_config().teams]


def test_set_cpo_email_duplicate(seeded_config, second_team_member):
    with pytest.raises(storage.AccountConflict) as exc:
        storage.set_cpo_email(second_team_member.id, "john@example.com")
    assert exc.value.field == "email"


def test_update_email_duplicate_caught_by_the_database_is_a_409(
    monkeypatch, seeded_config, second_team_member
):
    """Two requests pass the pre-check together; the constraint stops the second."""
    def conflict(*_a, **_kw):
        raise storage.AccountConflict("email")

    monkeypatch.setattr(admin_service, "set_cpo_email", conflict)
    with pytest.raises(AppError) as exc:
        admin_service.update_cpo_email(second_team_member.id, "fresh@example.com")
    assert (exc.value.status_code, exc.value.code) == (409, "email_exists")


def test_delete_cpo_keeps_the_team_while_a_login_remains(seeded_config, second_team_member):
    assert storage.delete_cpo(second_team_member.id) is True
    cfg = storage.load_config()
    assert [t.id for t in cfg.teams] == [seeded_config["team_id"]]
    assert [c.id for c in cfg.cpos] == [seeded_config["cpo_id"]]


def test_delete_cpo_last_login_deletes_only_its_own_team(seeded_config, seeded_menu):
    team, login = _team_with_login("bob")
    storage.insert_team_with_cpo(team, login)
    storage.create_menu(team.id, "Lunch")

    assert storage.delete_cpo(login.id) is True

    cfg = storage.load_config()
    assert [t.id for t in cfg.teams] == [seeded_config["team_id"]]
    assert storage.list_menus(team.id) == []
    assert len(storage.list_menus(seeded_config["team_id"])) == 1


def test_delete_cpo_unknown_id(seeded_config):
    assert storage.delete_cpo("nope") is False
    assert len(storage.load_config().teams) == 1


def test_delete_team_member_refuses_the_last_one(seeded_config, second_team_member):
    team_id = seeded_config["team_id"]
    assert storage.delete_team_member(team_id, second_team_member.id) is True
    assert storage.delete_team_member(team_id, seeded_config["cpo_id"]) is False
    assert len(storage.load_config().cpos) == 1


def test_delete_team_member_ignores_other_teams(seeded_config, second_team_member):
    team, login = _team_with_login("bob")
    storage.insert_team_with_cpo(team, login)
    assert storage.delete_team_member(team.id, second_team_member.id) is False
    assert storage.delete_team_member(seeded_config["team_id"], login.id) is False
    assert len(storage.load_config().cpos) == 3


def test_remove_team_member_when_a_peer_removed_the_other_first(
    monkeypatch, seeded_config, second_team_member
):
    """Both teammates remove each other; each saw two members. The loser gets
    the "last member" error instead of leaving the team without a login."""
    team_id = seeded_config["team_id"]
    real = team_service.delete_team_member

    def after_the_peer_won(t_id, member_id):
        storage.delete_team_member(team_id, seeded_config["cpo_id"])
        return real(t_id, member_id)

    monkeypatch.setattr(team_service, "delete_team_member", after_the_peer_won)
    with pytest.raises(AppError) as exc:
        team_service.remove_team_member(
            team_id, second_team_member.id,
            actor_cpo_id=second_team_member.id,
            current_password=SECOND_TEAM_MEMBER_PASSWORD,
        )

    assert exc.value.code == "last_team_member"
    assert [c.id for c in storage.load_config().cpos] == [second_team_member.id]


def test_delete_admin_refuses_the_last_one(seeded_config, second_admin):
    assert storage.delete_admin(second_admin.id) is True
    assert storage.delete_admin(1) is False
    assert len(storage.load_config().admins) == 1


def test_insert_admin_duplicate_username(seeded_config):
    with pytest.raises(storage.AccountConflict) as exc:
        storage.insert_admin(username="admin", password_hash="h", created_at=_now().isoformat())
    assert exc.value.field == "username"


# ---------------------------------------------------------------------------
# Invite redemption
# ---------------------------------------------------------------------------

def _invite(seeded_config):
    return team_service.create_invite(seeded_config["team_id"], seeded_config["cpo_id"])


def _login_for(team_id: str, username: str) -> CPORecord:
    return CPORecord(
        id=new_id(), team_id=team_id, username=username,
        email=f"{username}@example.com", password_hash="x", created_at=_now(),
    )


def test_redeem_invite_is_single_use(seeded_config):
    invite = _invite(seeded_config)
    team_id = seeded_config["team_id"]
    assert storage.redeem_invite(invite.id, _now().isoformat(), _login_for(team_id, "carol")) is True
    assert storage.redeem_invite(invite.id, _now().isoformat(), _login_for(team_id, "erin")) is False
    assert sorted(c.username for c in storage.load_config().cpos) == ["carol", "john"]


def test_redeem_invite_rejected_login_leaves_the_invite_usable(seeded_config):
    invite = _invite(seeded_config)
    team_id = seeded_config["team_id"]
    with pytest.raises(storage.AccountConflict):
        storage.redeem_invite(invite.id, _now().isoformat(), _login_for(team_id, "john"))
    assert storage.get_invite_by_token(invite.token).used_at is None
    assert storage.redeem_invite(invite.id, _now().isoformat(), _login_for(team_id, "carol")) is True


def test_redeem_invite_for_a_team_deleted_meanwhile(monkeypatch, seeded_config):
    """An admin deletes the team while the joiner's password is being hashed."""
    invite = _invite(seeded_config)
    _run_during_hashing(
        monkeypatch, team_service, lambda: storage.delete_cpo(seeded_config["cpo_id"])
    )
    with pytest.raises(AppError) as exc:
        team_service.redeem_invite(invite.token, "carol", "carol@example.com", NEW_PASSWORD)
    assert (exc.value.status_code, exc.value.code) == (404, "invite_invalid")
    assert storage.load_config().cpos == []
