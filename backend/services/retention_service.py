"""Data retention: what the app forgets, and when.

Three things happen here:

* the client IP of an order is blanked IP_RETENTION_DAYS after its session
  ended — it only serves to spot spam while the session runs;
* a team that set a retention period (teams.retention_days) has the sessions
  that ended longer ago than that deleted, orders included;
* a CPO can delete one closed session, or every closed session dated before
  a day, by hand.

Only closed sessions are ever touched. "Ended" is the scheduled end plus the
grace period — for a session that was force-closed early, the clock still
starts at its scheduled end, which errs on the side of keeping.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta

from fastapi import status

import config
import storage
from error_codes import AppError
from models import StatsSessionUsageRow
from utils import compute_session_status, now_utc, session_datetime

logger = logging.getLogger("uvicorn.error")


def _is_closed(s: StatsSessionUsageRow) -> bool:
    return compute_session_status(
        s.session_date, s.start_time, s.end_time, s.grace_period_minutes, s.closed_at
    ) == "closed"


def _ended_at(s: StatsSessionUsageRow) -> datetime:
    return session_datetime(s.session_date, s.end_time) + timedelta(minutes=s.grace_period_minutes)


def _ended_before(sessions: list[StatsSessionUsageRow], cutoff: datetime) -> list[str]:
    return [s.id for s in sessions if _is_closed(s) and _ended_at(s) < cutoff]


def _day_after(cutoff: datetime) -> str:
    """Upper bound for the SQL pre-filter, which only knows the session's
    date; the exact moment is then checked in Python."""
    return (cutoff + timedelta(days=1)).date().isoformat()


# ---------------------------------------------------------------------------
# Automatic
# ---------------------------------------------------------------------------

def run_once() -> dict:
    """Apply both automatic rules once. Returns what was done."""
    now = now_utc()

    ips_blanked = 0
    if config.IP_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=config.IP_RETENTION_DAYS)
        candidates = storage.list_session_schedules(dated_before=_day_after(cutoff), only_with_ip=True)
        ips_blanked = storage.blank_order_ips(_ended_before(candidates, cutoff))

    sessions_deleted = 0
    for team_id, days in storage.list_team_retention():
        cutoff = now - timedelta(days=days)
        candidates = storage.list_session_schedules(team_id=team_id, dated_before=_day_after(cutoff))
        sessions_deleted += storage.delete_sessions(team_id, _ended_before(candidates, cutoff))

    return {"ips_blanked": ips_blanked, "sessions_deleted": sessions_deleted}


async def run_forever() -> None:
    """Run at startup, then every RETENTION_INTERVAL_SECONDS. A failed run is
    logged and retried at the next interval — it never takes the app down."""
    while True:
        try:
            done = await asyncio.to_thread(run_once)
            if done["ips_blanked"] or done["sessions_deleted"]:
                logger.info(
                    "Retention: forgot the IP of %d order(s), deleted %d session(s)",
                    done["ips_blanked"], done["sessions_deleted"],
                )
        except Exception:  # noqa: BLE001 — must survive anything, see docstring
            logger.exception("Retention run failed")
        await asyncio.sleep(config.RETENTION_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# By hand
# ---------------------------------------------------------------------------

def delete_session(team_id: str, session_id: str) -> None:
    match = [s for s in storage.list_session_schedules(team_id=team_id) if s.id == session_id]
    if not match:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="session_not_found",
            message="Session not found",
        )
    if not _is_closed(match[0]):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="session_not_closed",
            message="Only a closed session can be deleted",
        )
    storage.delete_sessions(team_id, [session_id])


def purge_before(team_id: str, before: date) -> int:
    """Delete the team's closed sessions dated before `before`. A session that
    is still upcoming or open is skipped, whatever date was asked for."""
    candidates = storage.list_session_schedules(team_id=team_id, dated_before=before.isoformat())
    return storage.delete_sessions(team_id, [s.id for s in candidates if _is_closed(s)])
