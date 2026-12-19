"""
One-time import of the legacy JSON file storage into SQLite.

Runs at every startup but is a no-op once the database holds an admin
account. On the first boot after upgrading, it reads config.json and the
per-CPO data directories, inserts everything in a single transaction, then
archives the JSON files (DATA_DIR/{cpo_id} → DATA_DIR/_migrated_json/{cpo_id},
config.json → config.json.migrated, with its password hashes blanked) so the
originals survive as a backup.

Any parse or insert error rolls the transaction back, leaves the JSON files
untouched and aborts startup — the app never boots with partial data.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

import config
import schema as S
from db import get_engine
from models import MenuFile, Order
from utils import new_id

logger = logging.getLogger("uvicorn.error")

ARCHIVE_DIR_NAME = "_migrated_json"

# What the archived config.json keeps in place of each password hash. The
# hashes live in the database from the import on; a second copy lying in the
# config volume is only something to steal and crack offline.
REDACTED = "<redacted after import>"

# Hashes published in config.example.json up to v1.7 — their password
# ("changeme") is public, so an install must never start with them.
_PUBLISHED_EXAMPLE_HASHES = frozenset({
    "$2b$12$qKa6siKKz1cmnEFwuH/zR.1S5MBZalULPzXIiEtDptm4y9hD.ZJne",
    "$2b$12$KqL0dMS1rbhsGk0QVw8Jy.JJbIfD.2gmRWznimK1BlUcZLzT79efK",
})


def _check_not_example(cfg: "_LegacyConfig") -> None:
    """Abort the import if config.json is a copy of the example: either its
    placeholder hashes (nobody could log in) or the old example's real ones
    (everybody could)."""
    for account in [cfg.admin, *cfg.cpos]:
        h = account.password_hash
        if h in _PUBLISHED_EXAMPLE_HASHES or not h.startswith("$2"):
            raise ValueError(
                f"The password hash of '{account.username}' in {config.CONFIG_PATH} is the "
                "placeholder from config.example.json, not a real bcrypt hash. Remove the "
                "file and create the first admin with scripts/create_admin.py."
            )


def _redact_hashes(path: Path) -> bool:
    """Replace every password_hash in an archived config with REDACTED.
    Returns True if the file was rewritten."""
    data = _load_json(path)
    accounts = [data.get("admin"), *data.get("admins", []), *data.get("cpos", [])]
    stale = [a for a in accounts if isinstance(a, dict) and a.get("password_hash") not in (None, REDACTED)]
    if not stale:
        return False
    for account in stale:
        account["password_hash"] = REDACTED
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return True


def redact_archived_config() -> None:
    """Scrub the hashes out of config.json.migrated — at archive time, and at
    every startup for archives written before this existed. Best effort."""
    archived = Path(config.CONFIG_PATH + ".migrated")
    if not archived.is_file():
        return
    try:
        if _redact_hashes(archived):
            logger.info("Removed the password hashes from %s", archived)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        logger.warning("Could not remove the password hashes from %s (%s)", archived, exc)


# Legacy config.json shape: a single "admin" object without id/token_version
# (those columns arrived with multi-admin support), and one CPO row per team
# holding what is now split across teams + cpos (team_name/unique_link/
# currency/member_identifier/stats_reset_at live on TeamRecord today). Parsed
# with dedicated models because models.CPORecord no longer carries them.
class _LegacyAdmin(BaseModel):
    username: str
    password_hash: str
    created_at: datetime


class _LegacyCPO(BaseModel):
    id: str
    username: str
    email: str
    password_hash: str
    team_name: str
    unique_link: str
    created_at: datetime
    token_version: int = 0
    currency: str = "CHF"
    member_identifier: Literal["name", "email"] = "name"
    stats_reset_at: datetime | None = None


class _LegacyConfig(BaseModel):
    admin: _LegacyAdmin
    cpos: list[_LegacyCPO] = Field(default_factory=list)


# Legacy {cpo_id}/{session_id}.json shape: "cpo_id" instead of today's
# "team_id" (see SessionFile in models.py).
class _LegacySessionFile(BaseModel):
    id: str
    cpo_id: str
    team_name: str
    session_date: date
    start_time: str
    end_time: str
    grace_period_minutes: int = 2
    created_at: datetime
    closed_at: datetime | None = None
    menu_id: str | None = None
    orders: list[Order] = Field(default_factory=list)


def _load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def migrate_legacy_json_if_needed() -> None:
    redact_archived_config()
    engine = get_engine()
    with engine.begin() as conn:
        admin_count = conn.execute(select(func.count()).select_from(S.admins)).scalar()
        if admin_count:
            logger.info("Database already initialized — skipping legacy JSON import")
            return

        if not os.path.exists(config.CONFIG_PATH):
            logger.info(
                "No database content and no legacy config at %s — fresh install",
                config.CONFIG_PATH,
            )
            return

        logger.info("Importing legacy JSON data from %s", config.CONFIG_PATH)
        counts = {"cpos": 0, "menus": 0, "pizzas": 0, "sessions": 0, "orders": 0}
        current_file = config.CONFIG_PATH
        imported_dirs: list[Path] = []
        try:
            cfg = _LegacyConfig.model_validate(_load_json(Path(config.CONFIG_PATH)))
            _check_not_example(cfg)
            conn.execute(
                S.admins.insert().values(
                    id=1, token_version=0, **cfg.admin.model_dump(mode="json")
                )
            )
            for cpo in cfg.cpos:
                # Legacy layout was one CPO per team; reuse the CPO's own id
                # as the new team's id, same as Alembic migration 0006.
                data = cpo.model_dump(mode="json")
                conn.execute(S.teams.insert().values(
                    id=cpo.id,
                    team_name=data["team_name"],
                    unique_link=data["unique_link"],
                    currency=data["currency"],
                    member_identifier=data["member_identifier"],
                    stats_reset_at=data["stats_reset_at"],
                    created_at=data["created_at"],
                ))
                conn.execute(S.cpos.insert().values(
                    id=cpo.id,
                    team_id=cpo.id,
                    username=data["username"],
                    email=data["email"],
                    password_hash=data["password_hash"],
                    created_at=data["created_at"],
                    token_version=data["token_version"],
                ))
                counts["cpos"] += 1

                cpo_dir = Path(config.DATA_DIR) / cpo.id
                if not cpo_dir.is_dir():
                    continue
                imported_dirs.append(cpo_dir)

                menu_path = cpo_dir / "menu.json"
                default_menu_id: str | None = None
                # "Default" matches the menus table's server_default for
                # `name` — used below to backfill orders.menu_name.
                default_menu_name = "Default"
                if menu_path.exists():
                    current_file = str(menu_path)
                    menu = MenuFile.model_validate(_load_json(menu_path))
                    menu_id = default_menu_id = new_id()
                    conn.execute(
                        S.menus.insert().values(
                            id=menu_id,
                            team_id=cpo.id,
                            pizzeria_url=menu.pizzeria_url,
                        )
                    )
                    counts["menus"] += 1
                    for pizza in menu.pizzas:
                        conn.execute(
                            S.pizzas.insert().values(
                                menu_id=menu_id, **pizza.model_dump(mode="json")
                            )
                        )
                        counts["pizzas"] += 1

                for session_path in sorted(cpo_dir.glob("*.json")):
                    if session_path.name == "menu.json":
                        continue
                    current_file = str(session_path)
                    # Pydantic supplies defaults for fields missing in old
                    # files (order comment/received/quantity).
                    session = _LegacySessionFile.model_validate(_load_json(session_path))
                    session_data = session.model_dump(mode="json")
                    order_dicts = session_data.pop("orders")
                    session_data["team_id"] = session_data.pop("cpo_id")
                    # sessions no longer carries menu_id directly — the menu
                    # link lives in session_menus (see below).
                    session_data.pop("menu_id")
                    conn.execute(S.sessions.insert().values(**session_data))
                    counts["sessions"] += 1
                    # Legacy sessions were all served from the CPO's only menu.
                    if default_menu_id is not None:
                        conn.execute(S.session_menus.insert().values(
                            session_id=session.id, menu_id=default_menu_id,
                        ))
                    for order in order_dicts:
                        # Backfill the order-time menu snapshot the same way,
                        # so per-menu stats work for imported history too.
                        order["menu_id"] = default_menu_id
                        order["menu_name"] = default_menu_name if default_menu_id else None
                        conn.execute(S.orders.insert().values(**order))
                        counts["orders"] += 1
        except Exception:
            logger.error(
                "Legacy JSON import failed while processing %s — rolling back; "
                "JSON files are untouched. Fix the file and restart.",
                current_file,
            )
            raise

    # Import committed — archive the JSON tree (best effort; the admin-row
    # guard above prevents re-import even if archiving fails).
    logger.info(
        "Legacy JSON import complete: %(cpos)d CPOs, %(menus)d menus, "
        "%(pizzas)d pizzas, %(sessions)d sessions, %(orders)d orders",
        counts,
    )
    archive_root = Path(config.DATA_DIR) / ARCHIVE_DIR_NAME
    try:
        archive_root.mkdir(parents=True, exist_ok=True)
        for cpo_dir in imported_dirs:
            os.rename(cpo_dir, archive_root / cpo_dir.name)
        # Rename in place: the config volume may be a different mount.
        os.rename(config.CONFIG_PATH, config.CONFIG_PATH + ".migrated")
        redact_archived_config()
        logger.info("Legacy JSON files archived under %s", archive_root)
    except OSError as exc:
        logger.warning(
            "Could not archive legacy JSON files (%s). The data was imported "
            "and will not be re-imported; you may archive the files manually.",
            exc,
        )
