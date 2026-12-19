"""Argon2id hashing, and the move of legacy bcrypt hashes at login."""
import bcrypt

import storage
from tests.conftest import ADMIN_PASSWORD, CPO_PASSWORD
from utils import hash_password, needs_rehash, verify_password


def _bcrypt_hash(plain: str) -> str:
    # Minimum cost: these tests are about the format, not the work factor.
    return bcrypt.hashpw(plain.encode()[:72], bcrypt.gensalt(rounds=4)).decode()


def _cpo(seeded_config):
    cfg = storage.load_config()
    return next(c for c in cfg.cpos if c.id == seeded_config["cpo_id"])


def _admin(username="admin"):
    return next(a for a in storage.load_config().admins if a.username == username)


def _store_cpo_hash(seeded_config, hashed):
    """Plant a hash and return the row as it is afterwards."""
    return storage.set_cpo_password(seeded_config["cpo_id"], hashed)


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


# --- the functions -----------------------------------------------------------

def test_new_hashes_are_argon2id_with_the_configured_parameters():
    h = hash_password("Correct-Horse-42")
    assert h.startswith("$argon2id$")
    assert "m=19456,t=2,p=1" in h
    assert verify_password("Correct-Horse-42", h)
    assert not verify_password("correct-horse-42", h)
    assert not needs_rehash(h)


def test_a_bcrypt_hash_still_verifies_and_wants_a_rehash():
    h = _bcrypt_hash("Correct-Horse-42")
    assert verify_password("Correct-Horse-42", h)
    assert not verify_password("wrong", h)
    assert needs_rehash(h)


def test_an_argon2_hash_with_weaker_parameters_wants_a_rehash():
    from argon2 import PasswordHasher
    h = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("Correct-Horse-42")
    assert verify_password("Correct-Horse-42", h)
    assert needs_rehash(h)


def test_a_hash_in_no_known_format_never_verifies():
    for junk in ("", "plaintext", "REPLACE-ME-with-a-bcrypt-hash", "$argon2id$broken", "$2b$12$short"):
        assert not verify_password("anything", junk)
    assert not needs_rehash("plaintext")


def test_every_byte_of_a_long_password_counts():
    long_password = "x9!K" * 50                      # 200 bytes
    h = hash_password(long_password)
    assert verify_password(long_password, h)
    assert not verify_password(long_password[:-1] + "Z", h)   # differs after byte 72


# --- upgrade at login --------------------------------------------------------

def test_login_moves_a_bcrypt_hash_to_argon2_without_signing_anyone_out(client, seeded_config):
    before = _store_cpo_hash(seeded_config, _bcrypt_hash(CPO_PASSWORD))

    r = _login(client, "john", CPO_PASSWORD)
    assert r.status_code == 200

    after = _cpo(seeded_config)
    assert after.password_hash.startswith("$argon2id$")
    assert verify_password(CPO_PASSWORD, after.password_hash)
    assert after.token_version == before.token_version
    # The session just issued is valid, and the password still works.
    headers = {"Authorization": f"Bearer {r.cookies['cpo_token']}"}
    assert client.get("/api/cpo/me", headers=headers).status_code == 200
    assert _login(client, "john", CPO_PASSWORD).status_code == 200


def test_login_moves_an_admin_hash_too(client, seeded_config):
    admin = _admin()
    storage.set_admin_password(admin.id, _bcrypt_hash(ADMIN_PASSWORD))
    version = _admin().token_version

    assert _login(client, "admin", ADMIN_PASSWORD).status_code == 200

    assert _admin().password_hash.startswith("$argon2id$")
    assert _admin().token_version == version


def test_a_failed_login_leaves_the_bcrypt_hash_alone(client, seeded_config):
    legacy = _bcrypt_hash(CPO_PASSWORD)
    _store_cpo_hash(seeded_config, legacy)
    assert _login(client, "john", "not-the-password").status_code == 401
    assert _cpo(seeded_config).password_hash == legacy


def test_a_current_hash_is_not_rewritten_at_login(client, seeded_config):
    current = _cpo(seeded_config).password_hash
    assert _login(client, "john", CPO_PASSWORD).status_code == 200
    assert _cpo(seeded_config).password_hash == current


def test_a_bcrypt_password_over_72_bytes_logs_in_and_is_then_checked_in_full(client, seeded_config):
    """bcrypt ignored everything past byte 72; once moved to Argon2 the whole
    password counts."""
    long_password = "x9!" * 30                       # 90 bytes
    _store_cpo_hash(seeded_config, _bcrypt_hash(long_password))
    other_tail = long_password[:72] + "#" * 18

    assert _login(client, "john", long_password).status_code == 200
    assert _cpo(seeded_config).password_hash.startswith("$argon2id$")
    assert _login(client, "john", other_tail).status_code == 401
    assert _login(client, "john", long_password).status_code == 200


def test_the_upgrade_does_not_overwrite_a_password_changed_meanwhile(seeded_config):
    legacy = _bcrypt_hash(CPO_PASSWORD)
    _store_cpo_hash(seeded_config, legacy)
    # A reset lands between the login's password check and its upgrade write.
    reset = hash_password("Reset-By-Admin-77")
    version = storage.set_cpo_password(seeded_config["cpo_id"], reset).token_version

    applied = storage.upgrade_password_hash(
        "cpo", seeded_config["cpo_id"], hash_password(CPO_PASSWORD), expected_hash=legacy
    )

    assert applied is False
    after = _cpo(seeded_config)
    assert after.password_hash == reset
    assert after.token_version == version
