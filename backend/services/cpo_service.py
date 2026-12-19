import asyncio
import json
from datetime import date, timezone, datetime
from typing import AsyncGenerator

from fastapi import status

import login_guard
from config import SSE_MAX_STREAMS_PER_LOGIN, SSE_RECHECK_SECONDS
from error_codes import AppError
from models import (
    CPOResponse,
    CPORecord,
    Menu,
    MenuPortable,
    MenuResponse,
    Pizza,
    PortablePizzaItem,
    SessionFile,
    TeamRecord,
    UpdateMenuRequest,
)
from password_policy import validate_password
from storage import (
    AccountConflict,
    create_menu as storage_create_menu,
    delete_menu as storage_delete_menu,
    delete_order_for_cpo,
    get_cpo_token_version,
    get_default_menu,
    get_menu,
    list_menus,
    list_sessions,
    load_config,
    load_session,
    save_menu,
    save_session,
    set_default_menu as storage_set_default_menu,
    set_cpo_password,
    set_order_received_for_cpo,
    set_team_link,
    update_cpo_fields,
    update_team_fields,
)
from utils import compute_session_status, generate_link, hash_password, new_id, verify_password

_MENU_NOT_FOUND = "Menu not found"
_TEAM_NOT_FOUND = "Team not found"


# ---------------------------------------------------------------------------
# CPO profile
# ---------------------------------------------------------------------------

def _find_cpo(cfg, cpo_id: str) -> CPORecord:
    cpo = next((c for c in cfg.cpos if c.id == cpo_id), None)
    if cpo is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="cpo_not_found",
            message="CPO not found",
        )
    return cpo


def _find_team(cfg, team_id: str) -> TeamRecord:
    team = next((t for t in cfg.teams if t.id == team_id), None)
    if team is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="team_not_found",
            message=_TEAM_NOT_FOUND,
        )
    return team


def get_cpo(cpo_id: str) -> CPORecord:
    return _find_cpo(load_config(), cpo_id)


def get_team(team_id: str) -> TeamRecord:
    return _find_team(load_config(), team_id)


def get_profile(cpo_id: str) -> CPOResponse:
    """The logged-in CPO's own login joined with their team's settings."""
    cfg = load_config()
    cpo = _find_cpo(cfg, cpo_id)
    team = _find_team(cfg, cpo.team_id)
    return CPOResponse(
        id=cpo.id,
        username=cpo.username,
        email=cpo.email,
        team_id=team.id,
        team_name=team.team_name,
        unique_link=team.unique_link,
        created_at=cpo.created_at,
        currency=team.currency,
        member_identifier=team.member_identifier,
        default_grace_period_minutes=team.default_grace_period_minutes,
        allow_multiple_menus=team.allow_multiple_menus,
        retention_days=team.retention_days,
        language=cpo.language,
    )


def _update_team_setting(team_id: str, **fields) -> TeamRecord:
    """Persist one settings field via a targeted UPDATE.

    The settings page saves its fields in parallel, so these must not
    read-modify-write the whole config — see storage.update_team_fields.
    """
    team = update_team_fields(team_id, **fields)
    if team is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="team_not_found",
            message=_TEAM_NOT_FOUND,
        )
    return team


def update_team_name(team_id: str, team_name: str) -> TeamRecord:
    return _update_team_setting(team_id, team_name=team_name.strip())


def update_currency(team_id: str, currency: str) -> TeamRecord:
    return _update_team_setting(team_id, currency=currency.strip())


def update_member_identifier(team_id: str, member_identifier: str) -> TeamRecord:
    return _update_team_setting(team_id, member_identifier=member_identifier)


def update_default_grace_period(team_id: str, minutes: int) -> TeamRecord:
    return _update_team_setting(team_id, default_grace_period_minutes=minutes)


def update_allow_multiple_menus(team_id: str, allow_multiple_menus: bool) -> TeamRecord:
    return _update_team_setting(team_id, allow_multiple_menus=allow_multiple_menus)


def update_retention_days(team_id: str, retention_days: int | None) -> TeamRecord:
    # Only stores the period. The deleting is retention_service's job, on its
    # next run, so a mistaken choice can still be corrected before it bites.
    return _update_team_setting(team_id, retention_days=retention_days)


def regenerate_link(team_id: str) -> TeamRecord:
    """Give the team a fresh public order link.

    The link is the only thing protecting the order form, and it gets
    forwarded and bookmarked; this is how a team takes it back. The old link
    stops working immediately — also for a session that is open right now.
    """
    # A collision is ~1 in 10^28; the unique constraint catches it.
    for _ in range(3):
        try:
            team = set_team_link(team_id, generate_link())
        except AccountConflict:
            continue
        if team is None:
            raise AppError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="team_not_found",
                message=_TEAM_NOT_FOUND,
            )
        return team
    raise RuntimeError("Could not generate a unique team link")


def update_language(cpo_id: str, language: str | None) -> CPORecord:
    """Set this login's UI language. Keyed on the login id, not the team id:
    unlike the settings above, language is personal — teammates sharing a team
    each pick their own. None clears it back to "follow the browser"."""
    cpo = update_cpo_fields(cpo_id, language=language)
    if cpo is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="cpo_not_found",
            message="CPO not found",
        )
    return cpo


def require_own_password(cpo_id: str, current_password: str) -> CPORecord:
    """Check the logged-in CPO's own password before a sensitive action.

    A valid session alone is not enough to change a password or to take over
    or remove a teammate: an unattended browser or a stolen cookie would do.
    Failures count against the account's limit (login_guard), so this cannot
    be used to guess the password past the login form's limit.
    """
    cpo = _find_cpo(load_config(), cpo_id)
    login_guard.check(cpo.username)
    if not verify_password(current_password, cpo.password_hash):
        login_guard.record_failure(cpo.username)
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="current_password_incorrect",
            message="Current password is incorrect.",
        )
    login_guard.clear(cpo.username)
    return cpo


def change_password(cpo_id: str, current_password: str, new_password: str) -> None:
    cpo = require_own_password(cpo_id, current_password)
    validate_password(new_password, cpo.username)
    # expected_hash: only applies while the password just verified is still
    # the stored one — a reset that landed in between is not overwritten.
    updated = set_cpo_password(
        cpo_id, hash_password(new_password), expected_hash=cpo.password_hash
    )
    if updated is None:
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="current_password_incorrect",
            message="Current password is incorrect.",
        )


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def _session_to_dict(session: SessionFile, unique_link: str) -> dict:
    return {
        "id": session.id,
        "team_id": session.team_id,
        "team_name": session.team_name,
        "unique_link": unique_link,
        "session_date": session.session_date,
        "start_time": session.start_time,
        "end_time": session.end_time,
        "grace_period_minutes": session.grace_period_minutes,
        "status": compute_session_status(
            session.session_date,
            session.start_time,
            session.end_time,
            session.grace_period_minutes,
            session.closed_at,
        ),
        "created_at": session.created_at,
        "menu_ids": session.menu_ids,
    }


def _resolve_session_menus(team_id: str, menu_ids: list[str] | None, allow_multiple: bool) -> list[Menu]:
    """Menus a new session will serve: the requested ones, or the team's default.

    None (omitted) -> the team's current default menu, exactly as before
    multi-menu support existed. An explicit list must name at least one menu;
    more than one is only accepted when the team has opted into
    allow_multiple_menus. Duplicate ids are silently deduped (first
    occurrence kept) rather than rejected, matching the "repair, don't crash"
    pattern used elsewhere for CPO input.
    """
    if menu_ids is None:
        menu = get_default_menu(team_id)
        if menu is None:
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="no_menus",
                message="Create a menu before opening a session.",
            )
        return [menu]

    deduped = list(dict.fromkeys(menu_ids))
    if not deduped:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="menu_ids_required",
            message="Select at least one menu for the session.",
        )
    if len(deduped) > 1 and not allow_multiple:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="multiple_menus_not_allowed",
            message="This team has not enabled multiple menus per session.",
        )

    menus = []
    for menu_id in deduped:
        menu = get_menu(team_id, menu_id)
        if menu is None:
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="menu_not_found",
                message=_MENU_NOT_FOUND,
            )
        menus.append(menu)
    return menus


def create_session(
    team: TeamRecord,
    session_date: date,
    start_time: str,
    end_time: str,
    grace_period_minutes: int,
    menu_ids: list[str] | None = None,
) -> dict:
    # Session times are combined with session_date as a single calendar day
    # (see utils.session_datetime) — end_time <= start_time would place the
    # close instant before the session even opens, so the session would flip
    # straight from "upcoming" to "closed" the moment start_time arrives and
    # never accept an order. Reject rather than let that happen silently.
    if end_time <= start_time:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="end_before_start",
            message="End time must be after start time. Sessions spanning midnight are not supported yet.",
        )

    # Reject sessions whose close time has already passed — they would be
    # created as "closed" and never accept any orders.
    if compute_session_status(session_date, start_time, end_time, grace_period_minutes) == "closed":
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="session_end_passed",
            message="Session end time has already passed. Please set a future end time.",
        )

    menus = _resolve_session_menus(team.id, menu_ids, team.allow_multiple_menus)

    for s in list_sessions(team.id):
        st = compute_session_status(s.session_date, s.start_time, s.end_time, s.grace_period_minutes, s.closed_at)
        if st in ("upcoming", "active"):
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="session_already_open",
                message="Team already has an active or upcoming session",
            )

    session = SessionFile(
        id=new_id(),
        team_id=team.id,
        team_name=team.team_name,
        session_date=session_date,
        start_time=start_time,
        end_time=end_time,
        grace_period_minutes=grace_period_minutes,
        created_at=datetime.now(tz=timezone.utc),
        menu_ids=[m.id for m in menus],
    )
    save_session(session)
    return _session_to_dict(session, team.unique_link)


def get_sessions(team: TeamRecord) -> list[dict]:
    return [_session_to_dict(s, team.unique_link) for s in list_sessions(team.id)]


def get_session_or_404(team_id: str, session_id: str) -> SessionFile:
    session = load_session(team_id, session_id)
    if session is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="session_not_found",
            message="Session not found",
        )
    return session


# ---------------------------------------------------------------------------
# Menus
# ---------------------------------------------------------------------------

def _menu_to_response(menu: Menu) -> MenuResponse:
    return MenuResponse(
        id=menu.id,
        name=menu.name,
        is_default=menu.is_default,
        pizzeria_url=menu.pizzeria_url,
        pizza_count=len(menu.pizzas),
    )


def get_menu_or_404(team_id: str, menu_id: str) -> Menu:
    menu = get_menu(team_id, menu_id)
    if menu is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="menu_not_found",
            message=_MENU_NOT_FOUND,
        )
    return menu


def _check_menu_name(team_id: str, name: str, exclude_id: str | None = None) -> str:
    name = name.strip()
    if not name:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="menu_name_required",
            message="Menu name is required",
        )
    for m in list_menus(team_id):
        if m.name.lower() == name.lower() and m.id != exclude_id:
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="menu_name_exists",
                message="Menu name already exists",
            )
    return name


def get_menus(team_id: str) -> list[MenuResponse]:
    return [_menu_to_response(m) for m in list_menus(team_id)]


def create_menu(team_id: str, name: str, pizzeria_url: str | None = None) -> MenuResponse:
    name = _check_menu_name(team_id, name)
    menu = storage_create_menu(team_id, name, pizzeria_url)
    return _menu_to_response(menu)


def update_menu(team_id: str, menu_id: str, body: UpdateMenuRequest) -> MenuResponse:
    menu = get_menu_or_404(team_id, menu_id)
    if body.name is not None:
        menu.name = _check_menu_name(team_id, body.name, exclude_id=menu_id)
    # Omitted field keeps the current url; explicit null clears it.
    if "pizzeria_url" in body.model_fields_set:
        menu.pizzeria_url = body.pizzeria_url
    save_menu(menu)
    return _menu_to_response(menu)


def delete_menu(team_id: str, menu_id: str) -> None:
    get_menu_or_404(team_id, menu_id)
    for s in list_sessions(team_id):
        if menu_id not in s.menu_ids:
            continue
        st = compute_session_status(
            s.session_date, s.start_time, s.end_time,
            s.grace_period_minutes, s.closed_at,
        )
        if st in ("upcoming", "active"):
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="menu_in_use",
                message="Menu is used by an active or upcoming session",
            )
    storage_delete_menu(team_id, menu_id)


def set_default_menu(team_id: str, menu_id: str) -> None:
    if not storage_set_default_menu(team_id, menu_id):
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="menu_not_found",
            message=_MENU_NOT_FOUND,
        )


def get_menu_pizzas(team_id: str, menu_id: str) -> list[Pizza]:
    return get_menu_or_404(team_id, menu_id).pizzas


def add_pizza(team_id: str, menu_id: str, name: str, price: float) -> Pizza:
    menu = get_menu_or_404(team_id, menu_id)
    if any(p.name.lower() == name.lower() for p in menu.pizzas):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="pizza_name_exists",
            message="Pizza name already exists",
        )
    pizza = Pizza(id=new_id(), name=name, price=price)
    menu.pizzas.append(pizza)
    save_menu(menu)
    return pizza


def update_pizza(team_id: str, menu_id: str, pizza_id: str, name: str, price: float) -> Pizza:
    menu = get_menu_or_404(team_id, menu_id)
    pizza = next((p for p in menu.pizzas if p.id == pizza_id), None)
    if pizza is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="pizza_not_found",
            message="Pizza not found",
        )
    if any(p.name.lower() == name.lower() and p.id != pizza_id for p in menu.pizzas):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="pizza_name_exists",
            message="Pizza name already exists",
        )
    pizza.name = name
    pizza.price = price
    save_menu(menu)
    return pizza


def delete_pizza(team_id: str, menu_id: str, pizza_id: str) -> None:
    menu = get_menu_or_404(team_id, menu_id)
    before = len(menu.pizzas)
    menu.pizzas = [p for p in menu.pizzas if p.id != pizza_id]
    if len(menu.pizzas) == before:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="pizza_not_found",
            message="Pizza not found",
        )
    save_menu(menu)


def export_menu(team_id: str, menu_id: str) -> MenuPortable:
    menu = get_menu_or_404(team_id, menu_id)
    return MenuPortable(
        dishes=[PortablePizzaItem(name=p.name, price=p.price) for p in menu.pizzas],
        url=menu.pizzeria_url,
    )


def import_menu(team_id: str, menu_id: str, portable: MenuPortable) -> None:
    """Replace the menu's items and url with the imported file's content."""
    seen: set[str] = set()
    for item in portable.dishes:
        key = item.name.lower()
        if key in seen:
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="menu_import_duplicate_name",
                message=f"Duplicate dish name in import: '{item.name}'",
                params={"name": item.name},
            )
        seen.add(key)
    menu = get_menu_or_404(team_id, menu_id)
    menu.pizzas = [
        Pizza(id=new_id(), name=item.name, price=item.price) for item in portable.dishes
    ]
    menu.pizzeria_url = portable.url
    save_menu(menu)


# ---------------------------------------------------------------------------
# Order deletion (CPO action)
# ---------------------------------------------------------------------------

def delete_order(team_id: str, order_id: str) -> None:
    if not delete_order_for_cpo(team_id, order_id):
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="order_not_found",
            message="Order not found",
        )


def set_order_received(team_id: str, order_id: str, received: bool) -> None:
    if not set_order_received_for_cpo(team_id, order_id, received):
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="order_not_found",
            message="Order not found",
        )


# ---------------------------------------------------------------------------
# Force-close session
# ---------------------------------------------------------------------------

def close_session(team_id: str, session_id: str) -> dict:
    session = load_session(team_id, session_id)
    if session is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="session_not_found",
            message="Session not found",
        )

    current_status = compute_session_status(
        session.session_date, session.start_time, session.end_time,
        session.grace_period_minutes, session.closed_at,
    )
    if current_status == "closed":
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="session_already_closed",
            message="Session is already closed",
        )

    session.closed_at = datetime.now(tz=timezone.utc)
    save_session(session)

    team = get_team(team_id)
    return _session_to_dict(session, team.unique_link)


# ---------------------------------------------------------------------------
# SSE streaming
# ---------------------------------------------------------------------------

# Open dashboard streams per login. In-process only — assumes a single
# uvicorn process, like the rate limits.
_open_streams: dict[str, int] = {}


def check_stream_capacity(cpo_id: str) -> None:
    """Raise 429 if this login already holds its maximum of open streams."""
    if _open_streams.get(cpo_id, 0) >= SSE_MAX_STREAMS_PER_LOGIN:
        raise AppError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="too_many_streams",
            message="Too many live dashboards open for this account.",
        )


async def session_sse_events(
    team_id: str,
    session_id: str,
    *,
    cpo_id: str | None = None,
    token_version: int = 0,
) -> AsyncGenerator[str, None]:
    """
    Async generator that yields SSE-formatted strings.

    Polls the session file every second and emits an "update" event whenever
    the order count or status changes.  Terminates (and emits "session_closed")
    once the session is past its grace period.

    With cpo_id the stream belongs to that login: it counts against the
    login's limit of open streams, and it ends as soon as the login is signed
    out (token_version no longer matches) or deleted.
    """
    if cpo_id is None:
        async for chunk in _session_events(team_id, session_id, None, token_version):
            yield chunk
        return

    # The slot is taken and released inside the generator, so a response that
    # is never iterated cannot leak one.
    if _open_streams.get(cpo_id, 0) >= SSE_MAX_STREAMS_PER_LOGIN:
        yield "event: error\ndata: " + json.dumps({"message": "too many streams"}) + "\n\n"
        return
    _open_streams[cpo_id] = _open_streams.get(cpo_id, 0) + 1
    try:
        async for chunk in _session_events(team_id, session_id, cpo_id, token_version):
            yield chunk
    finally:
        remaining = _open_streams.get(cpo_id, 1) - 1
        if remaining > 0:
            _open_streams[cpo_id] = remaining
        else:
            _open_streams.pop(cpo_id, None)


async def _session_events(
    team_id: str, session_id: str, cpo_id: str | None, token_version: int
) -> AsyncGenerator[str, None]:
    from services.summary_service import build_summary

    last_hash: str | None = None
    ticks = 0

    while True:
        # Every SSE_RECHECK_SECONDS: is this login still signed in? Without
        # it a stream opened before a logout, password change or removal
        # from the team would keep delivering names and orders indefinitely.
        if cpo_id is not None and ticks % SSE_RECHECK_SECONDS == 0:
            current = await asyncio.to_thread(get_cpo_token_version, cpo_id)
            if current is None or current != token_version:
                yield "event: error\ndata: " + json.dumps({"message": "signed out"}) + "\n\n"
                return
        ticks += 1

        session = await asyncio.to_thread(load_session, team_id, session_id)
        if session is None:
            yield "event: error\ndata: " + json.dumps({"message": "session not found"}) + "\n\n"
            return

        sess_status = compute_session_status(
            session.session_date,
            session.start_time,
            session.end_time,
            session.grace_period_minutes,
            session.closed_at,
        )
        received_bits = ",".join(
            f"{o.id}:{int(o.received)}" for o in sorted(session.orders, key=lambda o: o.id)
        )
        current_hash = f"{len(session.orders)}-{sess_status}-{received_bits}"

        if current_hash != last_hash:
            last_hash = current_hash
            summary = build_summary(session)
            event_type = "session_closed" if sess_status == "closed" else "update"
            yield f"event: {event_type}\ndata: {summary.model_dump_json()}\n\n"

        if sess_status == "closed":
            return

        await asyncio.sleep(1)
