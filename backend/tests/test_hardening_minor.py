"""
Small hardening items: HSTS, the example config, the archived legacy config,
login on an empty database, password length, the wordlist, order caps.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import config
import main
import password_policy
import storage
from json_migration import REDACTED, migrate_legacy_json_if_needed
from services import order_service
from tests.test_orders import _add_active_session, _add_pizza, _unique_link
from utils import generate_link, hash_password

# Fixtures from conftest.py: client, tmp_storage, seeded_config, admin_headers, cpo_headers

REPO = Path(__file__).resolve().parents[2]
OLD_EXAMPLE_ADMIN_HASH = "$2b$12$qKa6siKKz1cmnEFwuH/zR.1S5MBZalULPzXIiEtDptm4y9hD.ZJne"


# ---------------------------------------------------------------------------
# 13 — HSTS
# ---------------------------------------------------------------------------

def test_hsts_is_sent_when_the_deployment_is_https(client, monkeypatch):
    monkeypatch.setattr(main, "COOKIE_SECURE", True)
    r = client.get("/api/health")
    assert r.headers["Strict-Transport-Security"] == "max-age=31536000"


def test_hsts_is_not_sent_on_a_plain_http_deployment(client, monkeypatch):
    monkeypatch.setattr(main, "COOKIE_SECURE", False)
    assert "Strict-Transport-Security" not in client.get("/api/health").headers


def test_hsts_is_also_on_error_responses(client, monkeypatch):
    monkeypatch.setattr(main, "COOKIE_SECURE", True)
    r = client.get("/api/cpo/me")
    assert r.status_code == 401
    assert "Strict-Transport-Security" in r.headers


# ---------------------------------------------------------------------------
# 14 — the example config holds no usable credentials
# ---------------------------------------------------------------------------

def _write_config(tmp_storage, data) -> Path:
    path = tmp_storage / "config" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _admin_count() -> int:
    try:
        return len(storage.load_config().admins)
    except FileNotFoundError:
        return 0


def test_example_config_has_no_real_hash():
    example = json.loads((REPO / "config" / "config.example.json").read_text(encoding="utf-8"))
    hashes = [example["admin"]["password_hash"], *(c["password_hash"] for c in example["cpos"])]
    assert hashes
    assert not any(h.startswith("$2") for h in hashes)
    assert "changeme" not in json.dumps(example)


def test_a_copy_of_the_example_is_not_imported(tmp_storage):
    example = (REPO / "config" / "config.example.json").read_text(encoding="utf-8")
    path = _write_config(tmp_storage, json.loads(example))

    with pytest.raises(ValueError, match="placeholder"):
        migrate_legacy_json_if_needed()

    assert _admin_count() == 0
    assert path.exists()                      # left in place, nothing archived
    assert not Path(str(path) + ".migrated").exists()


def test_the_old_published_example_is_not_imported_either(tmp_storage):
    now = datetime.now(tz=timezone.utc).isoformat()
    _write_config(tmp_storage, {
        "admin": {"username": "admin", "password_hash": OLD_EXAMPLE_ADMIN_HASH, "created_at": now},
        "cpos": [],
    })
    with pytest.raises(ValueError, match="placeholder"):
        migrate_legacy_json_if_needed()
    assert _admin_count() == 0


def test_a_placeholder_on_a_cpo_blocks_the_whole_import(tmp_storage):
    now = datetime.now(tz=timezone.utc).isoformat()
    _write_config(tmp_storage, {
        "admin": {"username": "admin", "password_hash": hash_password("pw"), "created_at": now},
        "cpos": [{
            "id": "11111111-1111-4111-8111-111111111111", "username": "john",
            "email": "john@example.com", "password_hash": "REPLACE-ME-with-a-bcrypt-hash",
            "team_name": "Engineering", "unique_link": generate_link(), "created_at": now,
        }],
    })
    with pytest.raises(ValueError, match="'john'"):
        migrate_legacy_json_if_needed()
    assert _admin_count() == 0


# ---------------------------------------------------------------------------
# Minor — the archived config keeps no password hashes
# ---------------------------------------------------------------------------

def _real_config():
    now = datetime.now(tz=timezone.utc).isoformat()
    return {
        "admin": {"username": "admin", "password_hash": hash_password("pw"), "created_at": now},
        "cpos": [{
            "id": "11111111-1111-4111-8111-111111111111", "username": "john",
            "email": "john@example.com", "password_hash": hash_password("pw"),
            "team_name": "Engineering", "unique_link": generate_link(), "created_at": now,
        }],
    }


def test_import_archives_the_config_without_hashes(tmp_storage):
    original = _real_config()
    path = _write_config(tmp_storage, original)

    migrate_legacy_json_if_needed()

    archived = json.loads(Path(str(path) + ".migrated").read_text(encoding="utf-8"))
    assert archived["admin"]["password_hash"] == REDACTED
    assert archived["cpos"][0]["password_hash"] == REDACTED
    assert "$2b$" not in json.dumps(archived)
    # Everything else is still the backup it was meant to be.
    assert archived["cpos"][0]["team_name"] == "Engineering"
    assert archived["admin"]["username"] == "admin"
    # And the database got the real hashes.
    cfg = storage.load_config()
    assert cfg.admins[0].password_hash == original["admin"]["password_hash"]
    assert cfg.cpos[0].password_hash == original["cpos"][0]["password_hash"]


def test_an_archive_from_before_is_scrubbed_at_startup(tmp_storage, seeded_config):
    archived = tmp_storage / "config" / "config.json.migrated"
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_text(json.dumps(_real_config()), encoding="utf-8")

    migrate_legacy_json_if_needed()     # database already initialised → import is skipped

    text = archived.read_text(encoding="utf-8")
    assert "$2b$" not in text
    assert text.count(REDACTED) == 2


def test_scrubbing_twice_leaves_the_file_alone(tmp_storage, seeded_config):
    archived = tmp_storage / "config" / "config.json.migrated"
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_text(json.dumps(_real_config()), encoding="utf-8")
    migrate_legacy_json_if_needed()
    first = archived.stat().st_mtime_ns, archived.read_text(encoding="utf-8")

    migrate_legacy_json_if_needed()

    assert (archived.stat().st_mtime_ns, archived.read_text(encoding="utf-8")) == first


@pytest.mark.parametrize("content", ["{ not json", "[]", '"text"', '{"cpos": "oops"}'])
def test_an_unreadable_archive_does_not_stop_startup(tmp_storage, seeded_config, content):
    archived = tmp_storage / "config" / "config.json.migrated"
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_text(content, encoding="utf-8")

    migrate_legacy_json_if_needed()

    assert archived.read_text(encoding="utf-8") == content


# ---------------------------------------------------------------------------
# Minor — login on a database with no admin
# ---------------------------------------------------------------------------

def test_login_on_an_empty_database_is_a_clear_503(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "whatever-123"})
    assert r.status_code == 503
    assert r.json()["code"] == "not_initialized"


# ---------------------------------------------------------------------------
# Minor — passwords beyond bcrypt's 72 bytes
# ---------------------------------------------------------------------------

def test_72_bytes_is_accepted_and_73_is_not():
    password_policy.validate_password("x9!" * 24, "alice")           # 72 bytes
    with pytest.raises(Exception) as exc:
        password_policy.validate_password("x9!" * 24 + "z", "alice")
    assert exc.value.code == "password_too_long"
    assert exc.value.params == {"max": 72}


def test_the_limit_counts_bytes_not_characters():
    with pytest.raises(Exception) as exc:
        password_policy.validate_password("é" * 37, "alice")         # 37 chars, 74 bytes
    assert exc.value.code == "password_too_long"


def test_change_password_rejects_an_over_long_password(client, seeded_config, cpo_headers):
    from tests.conftest import CPO_PASSWORD
    r = client.post(
        "/api/cpo/change-password",
        json={"current_password": CPO_PASSWORD, "new_password": "x9!" * 30},
        headers=cpo_headers,
    )
    assert r.status_code == 422
    assert r.json()["code"] == "password_too_long"
    # The old password still works.
    r = client.post("/api/auth/login", json={"username": "john", "password": CPO_PASSWORD})
    assert r.status_code == 200


def test_admin_cannot_create_an_account_with_an_over_long_password(client, admin_headers):
    r = client.post(
        "/api/admin/cpos",
        json={"username": "zoe", "email": "zoe@example.com", "team_name": "Ops",
              "initial_password": "x9!" * 30},
        headers=admin_headers,
    )
    assert r.status_code == 422
    assert r.json()["code"] == "password_too_long"


def test_an_existing_long_password_still_logs_in(client, seeded_config):
    """Accounts created before the limit keep working: verification clamps
    to 72 bytes exactly as hashing always did."""
    long_password = "x9!" * 30
    storage.set_cpo_password(seeded_config["cpo_id"], hash_password(long_password))
    r = client.post("/api/auth/login", json={"username": "john", "password": long_password})
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Minor — the wordlist check cannot silently switch itself off
# ---------------------------------------------------------------------------

def test_missing_wordlist_refuses_to_load(monkeypatch, tmp_path):
    monkeypatch.setattr(password_policy, "__file__", str(tmp_path / "password_policy.py"))
    with pytest.raises(RuntimeError, match="wordlist not found"):
        password_policy._load_wordlist()


def test_empty_wordlist_refuses_to_load(monkeypatch, tmp_path):
    (tmp_path / "wordlists").mkdir()
    (tmp_path / "wordlists" / "10k-worst-passwords.txt").write_text("\n\n", encoding="utf-8")
    monkeypatch.setattr(password_policy, "__file__", str(tmp_path / "password_policy.py"))
    with pytest.raises(RuntimeError, match="is empty"):
        password_policy._load_wordlist()


def test_the_shipped_wordlist_loads():
    exact, substring = password_policy._load_wordlist()
    assert "password" in exact
    assert len(exact) > 1000 and substring


# ---------------------------------------------------------------------------
# Minor — order submission: pizza id length, orders per session
# ---------------------------------------------------------------------------

@pytest.fixture()
def open_session(seeded_config):
    order_service._rate_limit.clear()
    pizza = _add_pizza(seeded_config)
    session = _add_active_session(seeded_config)
    yield {"link": _unique_link(seeded_config), "pizza": pizza, "session": session,
           "team": seeded_config["team_id"]}
    order_service._rate_limit.clear()


def _submit(client, link, pizza_id, n=1):
    order_service._rate_limit.clear()
    return client.post(
        f"/api/orders/{link}/submit",
        json={"items": [{"member_name": "Alice", "pizza_id": pizza_id}] * n},
    )


def test_over_long_pizza_id_is_rejected_before_it_is_echoed(client, open_session):
    r = _submit(client, open_session["link"], "A" * 65)
    assert r.status_code == 422
    r = _submit(client, open_session["link"], "A" * 64)
    assert r.status_code == 400
    assert r.json()["code"] == "pizza_not_in_menu"


def test_empty_pizza_id_is_rejected(client, open_session):
    assert _submit(client, open_session["link"], "").status_code == 422


def test_session_accepts_orders_up_to_the_cap_and_no_further(client, open_session, monkeypatch):
    monkeypatch.setattr(config, "MAX_ORDERS_PER_SESSION", 3)
    link, pizza = open_session["link"], open_session["pizza"].id

    assert _submit(client, link, pizza, n=2).status_code == 200
    assert _submit(client, link, pizza, n=1).status_code == 200

    r = _submit(client, link, pizza, n=1)
    assert r.status_code == 409
    assert r.json()["code"] == "session_full"
    assert len(storage.load_session(open_session["team"], open_session["session"].id).orders) == 3


def test_a_cart_that_would_cross_the_cap_is_refused_whole(client, open_session, monkeypatch):
    monkeypatch.setattr(config, "MAX_ORDERS_PER_SESSION", 3)
    link, pizza = open_session["link"], open_session["pizza"].id
    assert _submit(client, link, pizza, n=2).status_code == 200

    assert _submit(client, link, pizza, n=2).status_code == 409
    assert len(storage.load_session(open_session["team"], open_session["session"].id).orders) == 2


def test_deleting_an_order_frees_a_place(client, open_session, cpo_headers, monkeypatch):
    monkeypatch.setattr(config, "MAX_ORDERS_PER_SESSION", 1)
    link, pizza = open_session["link"], open_session["pizza"].id
    order_id = _submit(client, link, pizza).json()["order_ids"][0]
    assert _submit(client, link, pizza).status_code == 409

    assert client.delete(f"/api/cpo/orders/{order_id}", headers=cpo_headers).status_code == 204
    assert _submit(client, link, pizza).status_code == 200


def test_default_cap_is_far_above_a_real_lunch():
    assert config.MAX_ORDERS_PER_SESSION >= 500
