"""
SQLite persistence layer (SQLAlchemy Core).

Public API is unchanged from the JSON-file era: functions accept and return
the Pydantic models from models.py (ConfigFile, Menu, SessionFile, Order).
Tables live in schema.py; the engine in db.py.

Concurrency: every function runs in its own transaction; SQLite serializes
writers and WAL keeps readers unblocked, so no application-level lock is
needed. save_session() upserts the session row and upserts the orders it
carries but NEVER deletes orders — a stale in-memory copy (e.g. close_session's
load → set closed_at → save) cannot clobber an order inserted concurrently.
Order deletion only happens through delete_order_from_session().
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.sqlite import insert

import schema as S
from db import get_engine
from models import (
    AdminRecord,
    ConfigFile,
    CPORecord,
    Menu,
    Order,
    Pizza,
    SessionFile,
    SessionUsageRow,
    StatsSessionUsageRow,
    TeamInvite,
    TeamRecord,
)
from utils import new_id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _upsert(table, values: dict):
    """INSERT ... ON CONFLICT(pk) DO UPDATE for a single row."""
    stmt = insert(table).values(**values)
    pk_cols = [c.name for c in table.primary_key.columns]
    update_cols = {k: stmt.excluded[k] for k in values if k not in pk_cols}
    return stmt.on_conflict_do_update(index_elements=pk_cols, set_=update_cols)


def _orders_for_sessions(conn, session_ids: list[str]) -> dict[str, list[Order]]:
    """Load orders for the given sessions, preserving insertion order."""
    grouped: dict[str, list[Order]] = defaultdict(list)
    if not session_ids:
        return grouped
    rows = conn.execute(
        select(S.orders)
        .where(S.orders.c.session_id.in_(session_ids))
        # rowid preserves insertion order, like the old JSON orders array
        .order_by(text("rowid"))
    )
    for row in rows:
        grouped[row.session_id].append(Order.model_validate(dict(row._mapping)))
    return grouped


def _session_from_row(row, orders: list[Order], menu_ids: list[str]) -> SessionFile:
    data = dict(row._mapping)
    data["orders"] = orders
    data["menu_ids"] = menu_ids
    return SessionFile.model_validate(data)


def _menu_ids_for_sessions(conn, session_ids: list[str]) -> dict[str, list[str]]:
    """Load each session's menu ids, in the order they were attached."""
    grouped: dict[str, list[str]] = defaultdict(list)
    if not session_ids:
        return grouped
    rows = conn.execute(
        select(S.session_menus)
        .where(S.session_menus.c.session_id.in_(session_ids))
        .order_by(text("rowid"))
    )
    for row in rows:
        grouped[row.session_id].append(row.menu_id)
    return grouped


# ---------------------------------------------------------------------------
# Config (admin + CPO accounts)
# ---------------------------------------------------------------------------

def load_config() -> ConfigFile:
    with get_engine().begin() as conn:
        admin_rows = conn.execute(select(S.admins).order_by(S.admins.c.id)).all()
        if not admin_rows:
            raise FileNotFoundError(
                "No admin account in the database. "
                "Create one with scripts/create_admin.py."
            )
        admin_list = [AdminRecord.model_validate(dict(r._mapping)) for r in admin_rows]
        team_rows = conn.execute(select(S.teams).order_by(S.teams.c.created_at))
        team_list = [TeamRecord.model_validate(dict(r._mapping)) for r in team_rows]
        cpo_rows = conn.execute(select(S.cpos).order_by(S.cpos.c.created_at))
        cpo_list = [CPORecord.model_validate(dict(r._mapping)) for r in cpo_rows]
    return ConfigFile(admins=admin_list, cpos=cpo_list, teams=team_list)


def save_config(cfg: ConfigFile) -> None:
    """Write a whole config snapshot. Seeding only — tests and fixtures.

    NEVER call this from a request handler or a service. It is a
    read-modify-write of every account at once: it upserts each row from the
    caller's snapshot and deletes the logins and teams the snapshot does not
    contain. A request that loaded its snapshot before another request
    committed therefore reverts that request's password change (bringing back
    the old hash and token_version) or deletes the team or login it created —
    and password hashing keeps that window open for hundreds of milliseconds.
    Account changes go through the single-row functions below instead;
    tests/test_storage.py fails if a service or router references this name.
    """
    with get_engine().begin() as conn:
        # Admins are only upserted, never delete-synced: a stale in-memory
        # config must not silently drop admin accounts. Deletion goes through
        # delete_admin() exclusively.
        for admin in cfg.admins:
            conn.execute(_upsert(S.admins, admin.model_dump(mode="json")))
        # Teams before cpos: cpos.team_id references teams.id.
        for team in cfg.teams:
            conn.execute(_upsert(S.teams, team.model_dump(mode="json")))
        for cpo in cfg.cpos:
            conn.execute(_upsert(S.cpos, cpo.model_dump(mode="json")))
        # A login absent from cfg.cpos was removed — delete just that row.
        cpo_ids = [c.id for c in cfg.cpos]
        stmt = delete(S.cpos)
        if cpo_ids:
            stmt = stmt.where(S.cpos.c.id.not_in(cpo_ids))
        conn.execute(stmt)
        # A team absent from cfg.teams was removed — cascades any surviving
        # logins plus its menus, sessions and orders.
        team_ids = [t.id for t in cfg.teams]
        stmt = delete(S.teams)
        if team_ids:
            stmt = stmt.where(S.teams.c.id.not_in(team_ids))
        conn.execute(stmt)


def update_team_fields(team_id: str, **fields) -> Optional[TeamRecord]:
    """Update named columns on a single team row, leaving every other column alone.

    Settings changes must NOT go through load_config()/save_config(): that is a
    read-modify-write of the entire config, so two concurrent single-field
    updates each write back their own stale snapshot and the later one silently
    reverts the earlier. The settings page saves team name, currency and member
    identifier in parallel, which loses updates most of the time. A targeted
    UPDATE touches only the named columns, so parallel writes to different
    fields cannot clobber one another.

    Returns the refreshed record, or None if no team has that id.
    """
    unknown = set(fields) - set(S.teams.c.keys())
    if unknown:
        raise ValueError(f"Unknown teams column(s): {sorted(unknown)}")
    with get_engine().begin() as conn:
        if fields:
            conn.execute(update(S.teams).where(S.teams.c.id == team_id).values(**fields))
        row = conn.execute(select(S.teams).where(S.teams.c.id == team_id)).first()
    return TeamRecord.model_validate(dict(row._mapping)) if row else None


def _update_row_fields(table, pk_column, pk_value, model_cls, fields: dict):
    """Update named columns on a single row and return the refreshed record.

    Same reasoning as update_team_fields: load_config()/save_config() is a
    read-modify-write of the entire config, so a single-field save would
    revert whatever another in-flight request wrote to a different field.
    """
    unknown = set(fields) - set(table.c.keys())
    if unknown:
        raise ValueError(f"Unknown {table.name} column(s): {sorted(unknown)}")
    with get_engine().begin() as conn:
        if fields:
            conn.execute(update(table).where(pk_column == pk_value).values(**fields))
        row = conn.execute(select(table).where(pk_column == pk_value)).first()
    return model_cls.model_validate(dict(row._mapping)) if row else None


def update_cpo_fields(cpo_id: str, **fields) -> Optional[CPORecord]:
    """Update named columns on one CPO login row — see _update_row_fields."""
    return _update_row_fields(S.cpos, S.cpos.c.id, cpo_id, CPORecord, fields)


def update_admin_fields(admin_id: int, **fields) -> Optional[AdminRecord]:
    """Update named columns on one admin row — see _update_row_fields."""
    return _update_row_fields(S.admins, S.admins.c.id, admin_id, AdminRecord, fields)


def insert_admin(username: str, password_hash: str, created_at: str) -> AdminRecord:
    """Insert a new admin, letting SQLite assign the id.

    Raises AccountConflict("username") on a duplicate username.
    """
    try:
        with get_engine().begin() as conn:
            result = conn.execute(
                S.admins.insert().values(
                    username=username,
                    password_hash=password_hash,
                    created_at=created_at,
                )
            )
            admin_id = result.inserted_primary_key[0]
    except IntegrityError as exc:
        raise _account_conflict(exc) from exc
    return AdminRecord(
        id=admin_id,
        username=username,
        password_hash=password_hash,
        created_at=created_at,
    )


def delete_admin(admin_id: int) -> bool:
    """Delete one admin unless it is the last one.

    The "more than one admin" guard is part of the DELETE itself, so two
    admins deleting each other at the same moment cannot leave zero admins.
    Returns False when nothing was deleted (unknown id, or the last admin).
    """
    remaining = select(func.count()).select_from(S.admins).scalar_subquery()
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.admins).where(S.admins.c.id == admin_id, remaining > 1)
        )
    return result.rowcount > 0


# ---------------------------------------------------------------------------
# Account writes (single-row)
#
# Each function is one transaction that touches only the rows it names, and
# every transaction starts with its write, so SQLite's writer lock serializes
# it against the others. Nothing here writes back a snapshot read earlier.
# ---------------------------------------------------------------------------

class AccountConflict(Exception):
    """A database constraint rejected an account write.

    `field` names what collided: "username", "email", "unique_link", or
    "team" when the team the login belongs to no longer exists.
    """

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


def _account_conflict(exc: IntegrityError) -> AccountConflict:
    message = str(exc.orig).lower()
    if "foreign key" in message:
        return AccountConflict("team")
    for field in ("username", "email", "unique_link"):
        if f".{field}" in message:
            return AccountConflict(field)
    raise exc


def _set_password(table, model_cls, where: list, password_hash: str, expected_hash):
    """Store a new hash and bump token_version in a single UPDATE.

    token_version is incremented in SQL (not from a value read earlier), so
    concurrent changes each revoke the tokens issued before them. With
    expected_hash the UPDATE only applies while the row still holds the hash
    the caller verified the current password against.
    """
    if expected_hash is not None:
        where = [*where, table.c.password_hash == expected_hash]
    with get_engine().begin() as conn:
        row = conn.execute(
            update(table)
            .where(*where)
            .values(password_hash=password_hash, token_version=table.c.token_version + 1)
            .returning(*table.c)
        ).first()
    return model_cls.model_validate(dict(row._mapping)) if row else None


def set_cpo_password(
    cpo_id: str,
    password_hash: str,
    *,
    team_id: Optional[str] = None,
    expected_hash: Optional[str] = None,
) -> Optional[CPORecord]:
    """Change one login's password and revoke its tokens.

    team_id restricts the change to a login of that team (peer reset).
    Returns the refreshed record, or None if no row matched.
    """
    where = [S.cpos.c.id == cpo_id]
    if team_id is not None:
        where.append(S.cpos.c.team_id == team_id)
    return _set_password(S.cpos, CPORecord, where, password_hash, expected_hash)


def set_admin_password(
    admin_id: int, password_hash: str, *, expected_hash: Optional[str] = None
) -> Optional[AdminRecord]:
    """Change one admin's password and revoke its tokens — see set_cpo_password."""
    return _set_password(
        S.admins, AdminRecord, [S.admins.c.id == admin_id], password_hash, expected_hash
    )


def upgrade_password_hash(role: str, account_id, new_hash: str, expected_hash: str) -> bool:
    """Replace a stored hash of the same password with a stronger one.

    Unlike set_*_password this leaves token_version alone: the password did
    not change, so nobody is signed out. Only applies while the row still
    holds expected_hash, so it cannot overwrite a password change that landed
    in between.
    """
    table = _account_table(role)
    with get_engine().begin() as conn:
        result = conn.execute(
            update(table)
            .where(table.c.id == account_id, table.c.password_hash == expected_hash)
            .values(password_hash=new_hash)
        )
    return result.rowcount > 0


def record_login(role: str, account_id, at: str) -> None:
    """Note a successful sign-in. Touches last_login_at only — in particular
    not token_version, so recording a login never signs anybody out."""
    table = _account_table(role)
    with get_engine().begin() as conn:
        conn.execute(update(table).where(table.c.id == account_id).values(last_login_at=at))


def _account_table(role: str):
    if role == "admin":
        return S.admins
    if role == "cpo":
        return S.cpos
    raise ValueError(f"Unknown role: {role}")


def revoke_tokens(role: str, account_id, expected_version: int) -> bool:
    """Sign an account out everywhere by bumping its token_version.

    Only applies while the account is still at expected_version — the version
    inside the token being signed out — so an old, already-revoked token
    cannot be replayed to sign out the sessions that replaced it.
    """
    table = _account_table(role)
    with get_engine().begin() as conn:
        result = conn.execute(
            update(table)
            .where(table.c.id == account_id, table.c.token_version == expected_version)
            .values(token_version=table.c.token_version + 1)
        )
    return result.rowcount > 0


def get_cpo_token_version(cpo_id: str) -> Optional[int]:
    """One login's current token_version, or None if the login is gone.

    A single-column read for callers that re-check a session often (open
    dashboard streams) and should not load every account to do it.
    """
    with get_engine().begin() as conn:
        row = conn.execute(
            select(S.cpos.c.token_version).where(S.cpos.c.id == cpo_id)
        ).first()
    return row.token_version if row else None


def insert_team_with_cpo(team: TeamRecord, cpo: CPORecord) -> None:
    """Insert a new team and its first login, both or neither.

    Raises AccountConflict on a duplicate username, email or link.
    """
    try:
        with get_engine().begin() as conn:
            conn.execute(S.teams.insert().values(**team.model_dump(mode="json")))
            conn.execute(S.cpos.insert().values(**cpo.model_dump(mode="json")))
    except IntegrityError as exc:
        raise _account_conflict(exc) from exc


def set_cpo_email(cpo_id: str, email: str) -> Optional[CPORecord]:
    """Change one login's email. Raises AccountConflict("email") on a duplicate."""
    try:
        return update_cpo_fields(cpo_id, email=email)
    except IntegrityError as exc:
        raise _account_conflict(exc) from exc


def set_team_link(team_id: str, unique_link: str) -> Optional[TeamRecord]:
    """Replace a team's public order link; the old one stops resolving at once.

    Raises AccountConflict("unique_link") if another team already has it.
    """
    try:
        return update_team_fields(team_id, unique_link=unique_link)
    except IntegrityError as exc:
        raise _account_conflict(exc) from exc


def delete_cpo(cpo_id: str) -> bool:
    """Delete one login; if it was its team's last, delete the team too
    (menus, sessions and orders cascade). Returns False for an unknown id.

    The team is only removed while it has no login left, checked inside the
    same transaction — a login that joined just before is not swept away.
    """
    with get_engine().begin() as conn:
        row = conn.execute(
            delete(S.cpos).where(S.cpos.c.id == cpo_id).returning(S.cpos.c.team_id)
        ).first()
        if row is None:
            return False
        has_login = select(S.cpos.c.id).where(S.cpos.c.team_id == row.team_id).exists()
        conn.execute(delete(S.teams).where(S.teams.c.id == row.team_id, ~has_login))
    return True


def delete_team_member(team_id: str, cpo_id: str) -> bool:
    """Delete one login of a team unless it is the team's last.

    The guard is part of the DELETE, so two teammates removing each other at
    the same moment cannot leave the team without a login. Returns False when
    nothing was deleted (not a member of that team, or the last member).
    """
    members = (
        select(func.count())
        .select_from(S.cpos)
        .where(S.cpos.c.team_id == team_id)
        .scalar_subquery()
    )
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.cpos).where(
                S.cpos.c.id == cpo_id, S.cpos.c.team_id == team_id, members > 1
            )
        )
    return result.rowcount > 0


# ---------------------------------------------------------------------------
# Menus
#
# Invariant (kept inside each transaction): if a CPO has any menus, exactly
# one has is_default = 1 — backed by the ux_menus_one_default partial unique
# index. The index is checked per statement, so default swaps must always
# UNSET the old default before SETTING the new one.
# ---------------------------------------------------------------------------

def _pizzas_for_menus(conn, menu_ids: list[str]) -> dict[str, list[Pizza]]:
    """Load pizzas for the given menus, preserving insertion order."""
    grouped: dict[str, list[Pizza]] = defaultdict(list)
    if not menu_ids:
        return grouped
    rows = conn.execute(
        select(S.pizzas)
        .where(S.pizzas.c.menu_id.in_(menu_ids))
        .order_by(text("rowid"))
    )
    for row in rows:
        grouped[row.menu_id].append(Pizza.model_validate(dict(row._mapping)))
    return grouped


def _menu_from_row(row, pizzas: list[Pizza]) -> Menu:
    data = dict(row._mapping)
    data["pizzas"] = pizzas
    return Menu.model_validate(data)


def list_menus(team_id: str) -> list[Menu]:
    """All menus of a team in creation order, pizzas included."""
    with get_engine().begin() as conn:
        rows = conn.execute(
            select(S.menus).where(S.menus.c.team_id == team_id).order_by(text("rowid"))
        ).all()
        grouped = _pizzas_for_menus(conn, [r.id for r in rows])
    return [_menu_from_row(r, grouped[r.id]) for r in rows]


def _load_one_menu(conn, *where) -> Optional[Menu]:
    row = conn.execute(select(S.menus).where(*where)).first()
    if row is None:
        return None
    pizzas = _pizzas_for_menus(conn, [row.id])[row.id]
    return _menu_from_row(row, pizzas)


def get_menu(team_id: str, menu_id: str) -> Optional[Menu]:
    with get_engine().begin() as conn:
        return _load_one_menu(
            conn, S.menus.c.id == menu_id, S.menus.c.team_id == team_id
        )


def get_default_menu(team_id: str) -> Optional[Menu]:
    with get_engine().begin() as conn:
        return _load_one_menu(
            conn, S.menus.c.team_id == team_id, S.menus.c.is_default == 1
        )


def create_menu(team_id: str, name: str, pizzeria_url: str | None = None) -> Menu:
    """Insert an empty menu; the team's first menu becomes the default."""
    with get_engine().begin() as conn:
        has_menus = conn.execute(
            select(S.menus.c.id).where(S.menus.c.team_id == team_id).limit(1)
        ).first()
        menu = Menu(
            id=new_id(),
            team_id=team_id,
            name=name,
            is_default=has_menus is None,
            pizzeria_url=pizzeria_url,
        )
        conn.execute(
            S.menus.insert().values(
                id=menu.id,
                team_id=menu.team_id,
                name=menu.name,
                is_default=int(menu.is_default),
                pizzeria_url=menu.pizzeria_url,
            )
        )
    return menu


def save_menu(menu: Menu) -> None:
    """Update name/url and full-replace the pizza list of an existing menu.

    Deliberately never writes is_default — a stale in-memory Menu must not
    be able to violate the one-default invariant; use set_default_menu().
    """
    with get_engine().begin() as conn:
        result = conn.execute(
            update(S.menus)
            .where(S.menus.c.id == menu.id, S.menus.c.team_id == menu.team_id)
            .values(name=menu.name, pizzeria_url=menu.pizzeria_url)
        )
        if result.rowcount == 0:
            raise ValueError(f"Menu {menu.id} not found")
        conn.execute(delete(S.pizzas).where(S.pizzas.c.menu_id == menu.id))
        if menu.pizzas:
            conn.execute(
                S.pizzas.insert(),
                [{"menu_id": menu.id, **p.model_dump(mode="json")} for p in menu.pizzas],
            )


def set_default_menu(team_id: str, menu_id: str) -> bool:
    with get_engine().begin() as conn:
        target = conn.execute(
            select(S.menus.c.id).where(
                S.menus.c.id == menu_id, S.menus.c.team_id == team_id
            )
        ).first()
        if target is None:
            return False
        conn.execute(
            update(S.menus)
            .where(S.menus.c.team_id == team_id, S.menus.c.is_default == 1)
            .values(is_default=0)
        )
        conn.execute(
            update(S.menus).where(S.menus.c.id == menu_id).values(is_default=1)
        )
    return True


def delete_menu(team_id: str, menu_id: str) -> bool:
    """Delete a menu (pizzas and session_menus rows cascade; a menu still
    used by an active/upcoming session is blocked before this is called —
    see cpo_service.delete_menu).

    If the deleted menu was the default, the oldest remaining menu is
    promoted so the one-default invariant holds whenever menus exist.
    """
    with get_engine().begin() as conn:
        row = conn.execute(
            select(S.menus.c.is_default).where(
                S.menus.c.id == menu_id, S.menus.c.team_id == team_id
            )
        ).first()
        if row is None:
            return False
        conn.execute(delete(S.menus).where(S.menus.c.id == menu_id))
        if row.is_default:
            oldest = (
                select(S.menus.c.id)
                .where(S.menus.c.team_id == team_id)
                .order_by(text("rowid"))
                .limit(1)
                .scalar_subquery()
            )
            conn.execute(
                update(S.menus).where(S.menus.c.id == oldest).values(is_default=1)
            )
    return True


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def load_session(team_id: str, session_id: str) -> Optional[SessionFile]:
    with get_engine().begin() as conn:
        row = conn.execute(
            select(S.sessions).where(
                S.sessions.c.id == session_id, S.sessions.c.team_id == team_id
            )
        ).first()
        if row is None:
            return None
        orders = _orders_for_sessions(conn, [session_id])[session_id]
        menu_ids = _menu_ids_for_sessions(conn, [session_id])[session_id]
    return _session_from_row(row, orders, menu_ids)


def save_session(session: SessionFile) -> None:
    data = session.model_dump(mode="json")
    order_dicts = data.pop("orders")
    menu_ids = data.pop("menu_ids")
    with get_engine().begin() as conn:
        conn.execute(_upsert(S.sessions, data))
        for order in order_dicts:
            conn.execute(_upsert(S.orders, order))
        # Full-replace, like save_menu()'s pizza list: session_menus is small
        # and this keeps "which menus does this session serve" unambiguous
        # rather than diffing adds/removes.
        conn.execute(delete(S.session_menus).where(S.session_menus.c.session_id == session.id))
        if menu_ids:
            conn.execute(
                S.session_menus.insert(),
                [{"session_id": session.id, "menu_id": mid} for mid in menu_ids],
            )


def list_sessions(team_id: str) -> list[SessionFile]:
    with get_engine().begin() as conn:
        rows = conn.execute(
            select(S.sessions)
            .where(S.sessions.c.team_id == team_id)
            .order_by(S.sessions.c.created_at)
        ).all()
        session_ids = [r.id for r in rows]
        grouped = _orders_for_sessions(conn, session_ids)
        menu_ids = _menu_ids_for_sessions(conn, session_ids)
    return [_session_from_row(r, grouped[r.id], menu_ids[r.id]) for r in rows]


def list_session_stats() -> list[SessionUsageRow]:
    """All sessions across all teams with per-session order counts.

    Loads no order rows (counts only) so it stays O(2 queries) regardless
    of how many sessions/orders exist. Status (upcoming/active/closed) is
    NOT computed here; callers use utils.compute_session_status().
    """
    with get_engine().begin() as conn:
        counts = dict(
            conn.execute(
                select(S.orders.c.session_id, func.count())
                .group_by(S.orders.c.session_id)
            ).all()
        )
        rows = conn.execute(select(S.sessions)).all()
    return [
        SessionUsageRow.model_validate({**dict(r._mapping), "order_count": counts.get(r.id, 0)})
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Data retention (services/retention_service decides *which* sessions; these
# only select candidates and apply the result)
# ---------------------------------------------------------------------------

def list_session_schedules(
    team_id: Optional[str] = None,
    dated_before: Optional[str] = None,
    only_with_ip: bool = False,
) -> list[StatsSessionUsageRow]:
    """Schedule columns of sessions, without their orders.

    `dated_before` is an ISO date compared against session_date (exclusive);
    `only_with_ip` keeps the sessions that still hold an order with a client
    IP. item_count is not computed (always 0).
    """
    query = select(S.sessions)
    if team_id is not None:
        query = query.where(S.sessions.c.team_id == team_id)
    if dated_before is not None:
        query = query.where(S.sessions.c.session_date < dated_before)
    if only_with_ip:
        query = query.where(
            S.sessions.c.id.in_(
                select(S.orders.c.session_id).where(S.orders.c.client_ip != "")
            )
        )
    with get_engine().begin() as conn:
        rows = conn.execute(query).all()
    return [
        StatsSessionUsageRow.model_validate({**dict(r._mapping), "item_count": 0})
        for r in rows
    ]


def list_team_retention() -> list[tuple[str, int]]:
    """(team_id, retention_days) of every team that has a retention period."""
    with get_engine().begin() as conn:
        rows = conn.execute(
            select(S.teams.c.id, S.teams.c.retention_days)
            .where(S.teams.c.retention_days.is_not(None))
        ).all()
    return [(r.id, r.retention_days) for r in rows]


def delete_sessions(team_id: str, session_ids: list[str]) -> int:
    """Delete these sessions of one team; their orders and session_menus rows
    go with them (ON DELETE CASCADE). Returns how many were deleted."""
    if not session_ids:
        return 0
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.sessions).where(
                S.sessions.c.team_id == team_id, S.sessions.c.id.in_(session_ids)
            )
        )
    return result.rowcount


def blank_order_ips(session_ids: list[str]) -> int:
    """Forget the client IP of every order in these sessions. The column is
    NOT NULL, so "forgotten" is the empty string. Returns the orders changed."""
    if not session_ids:
        return 0
    with get_engine().begin() as conn:
        result = conn.execute(
            update(S.orders)
            .where(S.orders.c.session_id.in_(session_ids), S.orders.c.client_ip != "")
            .values(client_ip="")
        )
    return result.rowcount


# ---------------------------------------------------------------------------
# CPO statistics page
#
# All three functions accept an optional `since` cutoff (a CPO's
# stats_reset_at) filtered on sessions.created_at — the real wall-clock
# moment a session was opened, not the scheduled session_date, so "reset"
# has an unambiguous, immediate effect. Like list_session_stats(), these
# stay GROUP BY-only queries and never load raw order rows.
# ---------------------------------------------------------------------------

def get_recent_sessions(
    team_id: str, limit: int = 5, since: Optional[datetime] = None
) -> list[StatsSessionUsageRow]:
    """Most recent sessions (any status) for a team, with summed item counts."""
    with get_engine().begin() as conn:
        query = select(S.sessions).where(S.sessions.c.team_id == team_id)
        if since is not None:
            query = query.where(S.sessions.c.created_at >= since.isoformat())
        query = query.order_by(
            S.sessions.c.session_date.desc(),
            S.sessions.c.start_time.desc(),
            S.sessions.c.created_at.desc(),
        ).limit(limit)
        rows = conn.execute(query).all()

        session_ids = [r.id for r in rows]
        item_counts = dict(
            conn.execute(
                select(S.orders.c.session_id, func.sum(S.orders.c.quantity))
                .where(S.orders.c.session_id.in_(session_ids))
                .group_by(S.orders.c.session_id)
            ).all()
        ) if session_ids else {}

    return [
        StatsSessionUsageRow.model_validate(
            {**dict(r._mapping), "item_count": item_counts.get(r.id, 0)}
        )
        for r in rows
    ]


def get_menu_stats(team_id: str, since: Optional[datetime] = None) -> list[dict]:
    """Per-menu use count + top-3 plates/people, for every menu the team owns.

    use_count counts sessions that served the menu (via session_menus) even
    with zero orders. top_plates/top_people are sourced from orders.menu_id —
    the order-time snapshot — rather than session_menus, so a menu's history
    stays correct even after it's dropped from a session or deleted entirely
    (orders whose menu_id snapshot is NULL, written before that column
    existed, are excluded here on purpose; they still count toward
    get_general_stats()).
    """
    with get_engine().begin() as conn:
        menu_rows = conn.execute(
            select(S.menus.c.id, S.menus.c.name)
            .where(S.menus.c.team_id == team_id)
            .order_by(text("rowid"))
        ).all()

        session_filter = [S.sessions.c.team_id == team_id]
        if since is not None:
            session_filter.append(S.sessions.c.created_at >= since.isoformat())

        use_join = S.session_menus.join(S.sessions, S.session_menus.c.session_id == S.sessions.c.id)
        use_counts = dict(
            conn.execute(
                select(S.session_menus.c.menu_id, func.count(func.distinct(S.session_menus.c.session_id)))
                .select_from(use_join)
                .where(*session_filter)
                .group_by(S.session_menus.c.menu_id)
            ).all()
        )

        order_filter = [*session_filter, S.orders.c.menu_id.is_not(None)]
        joined = S.orders.join(S.sessions, S.orders.c.session_id == S.sessions.c.id)
        plate_rows = conn.execute(
            select(S.orders.c.menu_id, S.orders.c.pizza_name, func.sum(S.orders.c.quantity))
            .select_from(joined)
            .where(*order_filter)
            .group_by(S.orders.c.menu_id, S.orders.c.pizza_name)
        ).all()
        people_rows = conn.execute(
            select(S.orders.c.menu_id, S.orders.c.member_name, func.sum(S.orders.c.quantity))
            .select_from(joined)
            .where(*order_filter)
            .group_by(S.orders.c.menu_id, S.orders.c.member_name)
        ).all()

    plate_counts: dict[str, dict[str, int]] = defaultdict(dict)
    for menu_id, pizza_name, count in plate_rows:
        plate_counts[menu_id][pizza_name] = count
    people_counts: dict[str, dict[str, int]] = defaultdict(dict)
    for menu_id, member_name, count in people_rows:
        people_counts[menu_id][member_name] = count

    def top3(counts: dict[str, int]) -> list[tuple[str, int]]:
        # Ties broken alphabetically for a stable, predictable ranking.
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]

    return [
        {
            "menu_id": m.id,
            "menu_name": m.name,
            "use_count": use_counts.get(m.id, 0),
            "top_plates": top3(plate_counts.get(m.id, {})),
            "top_people": top3(people_counts.get(m.id, {})),
        }
        for m in menu_rows
    ]


def get_general_stats(team_id: str, since: Optional[datetime] = None) -> dict:
    """Total sessions + distinct member/plate counts across a team's whole history."""
    with get_engine().begin() as conn:
        session_filter = [S.sessions.c.team_id == team_id]
        if since is not None:
            session_filter.append(S.sessions.c.created_at >= since.isoformat())

        total_sessions = conn.execute(
            select(func.count()).select_from(S.sessions).where(*session_filter)
        ).scalar_one()

        distinct_row = conn.execute(
            select(
                func.count(func.distinct(S.orders.c.member_name)),
                func.count(func.distinct(S.orders.c.pizza_name)),
            )
            .select_from(S.orders.join(S.sessions, S.orders.c.session_id == S.sessions.c.id))
            .where(*session_filter)
        ).first()

    return {
        "total_sessions": total_sessions,
        "distinct_members": distinct_row[0] or 0,
        "distinct_plates": distinct_row[1] or 0,
    }


def find_team_by_link(unique_link: str) -> Optional[TeamRecord]:
    """Return the team whose permanent public link matches unique_link."""
    with get_engine().begin() as conn:
        row = conn.execute(
            select(S.teams).where(S.teams.c.unique_link == unique_link)
        ).first()
    return TeamRecord.model_validate(dict(row._mapping)) if row else None


def find_session_by_link(unique_link: str) -> Optional[tuple[str, SessionFile]]:
    """Return (team_id, session) for the most recent session of the team owning unique_link."""
    with get_engine().begin() as conn:
        team_row = conn.execute(
            select(S.teams.c.id).where(S.teams.c.unique_link == unique_link)
        ).first()
        if team_row is None:
            return None
        row = conn.execute(
            select(S.sessions)
            .where(S.sessions.c.team_id == team_row.id)
            .order_by(S.sessions.c.created_at.desc())
            .limit(1)
        ).first()
        if row is None:
            return None
        orders = _orders_for_sessions(conn, [row.id])[row.id]
        menu_ids = _menu_ids_for_sessions(conn, [row.id])[row.id]
    return team_row.id, _session_from_row(row, orders, menu_ids)


# ---------------------------------------------------------------------------
# Order mutations
# ---------------------------------------------------------------------------

def add_orders_to_session(team_id: str, session_id: str, orders: list[Order]) -> None:
    with get_engine().begin() as conn:
        exists = conn.execute(
            select(S.sessions.c.id).where(
                S.sessions.c.id == session_id, S.sessions.c.team_id == team_id
            )
        ).first()
        if exists is None:
            raise ValueError(f"Session {session_id} not found")
        if orders:
            conn.execute(
                S.orders.insert(), [o.model_dump(mode="json") for o in orders]
            )


def add_order_to_session(team_id: str, session_id: str, order: Order) -> None:
    add_orders_to_session(team_id, session_id, [order])


def _owned_session_ids(team_id: str, session_id: str):
    return select(S.sessions.c.id).where(
        S.sessions.c.id == session_id, S.sessions.c.team_id == team_id
    )


def delete_order_from_session(team_id: str, session_id: str, order_id: str) -> bool:
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.orders).where(
                S.orders.c.id == order_id,
                S.orders.c.session_id.in_(_owned_session_ids(team_id, session_id)),
            )
        )
    return result.rowcount > 0


def set_order_received(team_id: str, session_id: str, order_id: str, received: bool) -> bool:
    with get_engine().begin() as conn:
        result = conn.execute(
            update(S.orders)
            .where(
                S.orders.c.id == order_id,
                S.orders.c.session_id.in_(_owned_session_ids(team_id, session_id)),
            )
            .values(received=received)
        )
    return result.rowcount > 0


def _team_session_ids(team_id: str):
    return select(S.sessions.c.id).where(S.sessions.c.team_id == team_id)


def delete_order_for_cpo(team_id: str, order_id: str) -> bool:
    """Delete an order from whichever of the team's sessions holds it.

    Used by the dashboard's delete action, which knows only the order_id —
    a single query scoped to the team, rather than the caller looping over
    every session trying delete_order_from_session() on each one.
    """
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.orders).where(
                S.orders.c.id == order_id,
                S.orders.c.session_id.in_(_team_session_ids(team_id)),
            )
        )
    return result.rowcount > 0


def set_order_received_for_cpo(team_id: str, order_id: str, received: bool) -> bool:
    """Update an order's received flag in whichever of the team's sessions holds it."""
    with get_engine().begin() as conn:
        result = conn.execute(
            update(S.orders)
            .where(
                S.orders.c.id == order_id,
                S.orders.c.session_id.in_(_team_session_ids(team_id)),
            )
            .values(received=received)
        )
    return result.rowcount > 0


# ---------------------------------------------------------------------------
# Team invites
# ---------------------------------------------------------------------------

def create_invite(invite: TeamInvite) -> None:
    with get_engine().begin() as conn:
        conn.execute(S.team_invites.insert().values(**invite.model_dump(mode="json")))


def get_invite_by_token(token: str) -> Optional[TeamInvite]:
    with get_engine().begin() as conn:
        row = conn.execute(
            select(S.team_invites).where(S.team_invites.c.token == token)
        ).first()
    return TeamInvite.model_validate(dict(row._mapping)) if row else None


def list_invites(team_id: str) -> list[TeamInvite]:
    with get_engine().begin() as conn:
        rows = conn.execute(
            select(S.team_invites)
            .where(S.team_invites.c.team_id == team_id)
            .order_by(S.team_invites.c.created_at)
        ).all()
    return [TeamInvite.model_validate(dict(r._mapping)) for r in rows]


def delete_invite(team_id: str, invite_id: str) -> bool:
    with get_engine().begin() as conn:
        result = conn.execute(
            delete(S.team_invites).where(
                S.team_invites.c.id == invite_id, S.team_invites.c.team_id == team_id
            )
        )
    return result.rowcount > 0


def mark_invite_used(invite_id: str, used_at: str) -> bool:
    with get_engine().begin() as conn:
        result = conn.execute(
            update(S.team_invites)
            .where(S.team_invites.c.id == invite_id, S.team_invites.c.used_at.is_(None))
            .values(used_at=used_at)
        )
    return result.rowcount > 0


def redeem_invite(invite_id: str, used_at: str, cpo: CPORecord) -> bool:
    """Mark an invite used and insert the login it creates, both or neither.

    Single-use and race-safe: the UPDATE only matches while used_at is still
    NULL, so of two simultaneous redemptions one gets False. If the insert
    is rejected (AccountConflict) the invite is rolled back to unused.
    """
    try:
        with get_engine().begin() as conn:
            result = conn.execute(
                update(S.team_invites)
                .where(
                    S.team_invites.c.id == invite_id,
                    S.team_invites.c.used_at.is_(None),
                )
                .values(used_at=used_at)
            )
            if result.rowcount == 0:
                return False
            conn.execute(S.cpos.insert().values(**cpo.model_dump(mode="json")))
    except IntegrityError as exc:
        raise _account_conflict(exc) from exc
    return True
