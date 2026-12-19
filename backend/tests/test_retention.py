"""
Data retention: IPs forgotten after the session, per-team automatic deletion
of old sessions, and the manual delete/purge endpoints.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select

import config
import db
import schema as S
import storage
from models import CPORecord, Order, SessionFile, TeamRecord
from services import retention_service
from utils import generate_link, hash_password, new_id, now_utc

# Fixtures from conftest.py: client, seeded_config, cpo_headers


def _session(team_id, *, ended_days_ago=None, closed_at=None, grace=2, start=None, end=None):
    """A one-hour session whose scheduled end was `ended_days_ago` days ago
    (negative = still to come), or an explicit start/end pair."""
    if end is None:
        end = now_utc() - timedelta(days=ended_days_ago)
        start = end - timedelta(hours=1)
    session = SessionFile(
        id=new_id(),
        team_id=team_id,
        team_name="Engineering",
        session_date=start.date(),
        start_time=start.strftime("%H:%M"),
        end_time=end.strftime("%H:%M"),
        grace_period_minutes=grace,
        created_at=datetime.now(tz=timezone.utc),
        closed_at=closed_at,
    )
    storage.save_session(session)
    return session


def _order(team_id, session_id, ip="10.0.0.7", member="alice@example.com"):
    order = Order(
        id=new_id(), session_id=session_id, member_name=member, pizza_id="p1",
        pizza_name="Margherita", pizza_price=12.5, quantity=1, total_price=12.5,
        created_at=datetime.now(tz=timezone.utc), client_ip=ip,
    )
    storage.add_orders_to_session(team_id, session_id, [order])
    return order


def _ips(team_id, session_id):
    return [o.client_ip for o in storage.load_session(team_id, session_id).orders]


def _other_team():
    team_id = new_id()
    now = datetime.now(tz=timezone.utc)
    storage.insert_team_with_cpo(
        TeamRecord(id=team_id, team_name="Sales", unique_link=generate_link(), created_at=now),
        CPORecord(
            id=new_id(), team_id=team_id, username="sally", email="sally@example.com",
            password_hash=hash_password("unused-pass-77"), created_at=now,
        ),
    )
    return team_id


def _session_ids(team_id):
    return {s.id for s in storage.list_sessions(team_id)}


# ---------------------------------------------------------------------------
# A — client IPs are forgotten after the session
# ---------------------------------------------------------------------------

def test_ip_is_blanked_once_the_session_ended_long_enough_ago(seeded_config):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=8)
    recent = _session(team, ended_days_ago=6)
    _order(team, old.id)
    _order(team, old.id, ip="10.0.0.8")
    _order(team, recent.id)

    done = retention_service.run_once()

    assert done == {"ips_blanked": 2, "sessions_deleted": 0}
    assert _ips(team, old.id) == ["", ""]
    assert _ips(team, recent.id) == ["10.0.0.7"]


def test_blanking_keeps_everything_else_on_the_order(seeded_config):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=30)
    order = _order(team, old.id)

    retention_service.run_once()

    kept = storage.load_session(team, old.id).orders[0]
    assert kept.model_dump(exclude={"client_ip"}) == order.model_dump(exclude={"client_ip"})


def test_ip_blanking_is_idempotent(seeded_config):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=30)
    _order(team, old.id)
    assert retention_service.run_once()["ips_blanked"] == 1
    assert retention_service.run_once()["ips_blanked"] == 0


def test_ip_period_boundary_is_the_scheduled_end_plus_grace(seeded_config):
    team = seeded_config["team_id"]
    just_inside = _session(team, ended_days_ago=7, grace=10)   # ended 7 d minus 10 min ago
    just_outside = _session(team, ended_days_ago=7, grace=0)   # ended 7 d and a moment ago
    _order(team, just_inside.id)
    _order(team, just_outside.id)

    retention_service.run_once()

    assert _ips(team, just_inside.id) == ["10.0.0.7"]
    assert _ips(team, just_outside.id) == [""]


def test_ip_period_is_configurable_and_zero_keeps_ips(seeded_config, monkeypatch):
    team = seeded_config["team_id"]
    session = _session(team, ended_days_ago=3)
    _order(team, session.id)

    monkeypatch.setattr(config, "IP_RETENTION_DAYS", 0)
    assert retention_service.run_once()["ips_blanked"] == 0
    monkeypatch.setattr(config, "IP_RETENTION_DAYS", 2)
    assert retention_service.run_once()["ips_blanked"] == 1


def test_ip_of_an_open_session_is_never_blanked(seeded_config, monkeypatch):
    team = seeded_config["team_id"]
    now = now_utc()
    open_now = _session(team, start=now - timedelta(minutes=30), end=now + timedelta(minutes=30))
    # Scheduled end long past, but an enormous grace period keeps it open.
    long_grace = _session(team, ended_days_ago=2, grace=60 * 24 * 5)
    _order(team, open_now.id)
    _order(team, long_grace.id)
    monkeypatch.setattr(config, "IP_RETENTION_DAYS", 1)

    assert retention_service.run_once()["ips_blanked"] == 0


def test_summary_of_an_old_session_shows_an_empty_ip(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=30)
    _order(team, old.id)
    retention_service.run_once()

    r = client.get(f"/api/cpo/sessions/{old.id}/summary", headers=cpo_headers)
    assert r.status_code == 200
    assert [row["client_ip"] for row in r.json()["distribution"]] == [""]


# ---------------------------------------------------------------------------
# B — per-team retention period
# ---------------------------------------------------------------------------

def test_retention_is_off_by_default(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    ancient = _session(team, ended_days_ago=3000)
    _order(team, ancient.id)

    assert client.get("/api/cpo/me", headers=cpo_headers).json()["retention_days"] is None
    assert retention_service.run_once()["sessions_deleted"] == 0
    assert _session_ids(team) == {ancient.id}


def test_setting_and_clearing_the_period(client, seeded_config, cpo_headers):
    r = client.patch("/api/cpo/retention-days", json={"retention_days": 90}, headers=cpo_headers)
    assert r.status_code == 200
    assert r.json()["retention_days"] == 90
    assert client.get("/api/cpo/me", headers=cpo_headers).json()["retention_days"] == 90

    r = client.patch("/api/cpo/retention-days", json={"retention_days": None}, headers=cpo_headers)
    assert r.status_code == 200
    assert r.json()["retention_days"] is None


@pytest.mark.parametrize("bad", [0, -5, 3651, "ninety", 1.5])
def test_invalid_period_is_rejected(client, seeded_config, cpo_headers, bad):
    r = client.patch("/api/cpo/retention-days", json={"retention_days": bad}, headers=cpo_headers)
    assert r.status_code == 422


def test_period_must_be_sent_explicitly(client, seeded_config, cpo_headers):
    assert client.patch("/api/cpo/retention-days", json={}, headers=cpo_headers).status_code == 422


def test_setting_the_period_needs_a_login(client, seeded_config):
    assert client.patch("/api/cpo/retention-days", json={"retention_days": 30}).status_code == 401


def test_setting_the_period_deletes_nothing_by_itself(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=400)
    client.patch("/api/cpo/retention-days", json={"retention_days": 30}, headers=cpo_headers)
    assert _session_ids(team) == {old.id}


def test_sessions_past_the_period_are_deleted_with_their_orders(seeded_config):
    team = seeded_config["team_id"]
    storage.update_team_fields(team, retention_days=30)
    old = _session(team, ended_days_ago=31)
    kept = _session(team, ended_days_ago=29)
    _order(team, old.id)
    _order(team, kept.id)

    assert retention_service.run_once()["sessions_deleted"] == 1

    assert _session_ids(team) == {kept.id}
    with db.get_engine().begin() as conn:
        remaining = conn.execute(select(S.orders.c.session_id)).scalars().all()
    assert remaining == [kept.id]


def test_retention_only_touches_the_team_that_set_it(seeded_config):
    team = seeded_config["team_id"]
    other = _other_team()
    storage.update_team_fields(team, retention_days=30)
    mine = _session(team, ended_days_ago=100)
    theirs = _session(other, ended_days_ago=100)

    retention_service.run_once()

    assert _session_ids(team) == set()
    assert _session_ids(other) == {theirs.id}
    assert mine.id not in _session_ids(other)


def test_each_team_has_its_own_period(seeded_config):
    team = seeded_config["team_id"]
    other = _other_team()
    storage.update_team_fields(team, retention_days=30)
    storage.update_team_fields(other, retention_days=365)
    _session(team, ended_days_ago=100)
    theirs = _session(other, ended_days_ago=100)
    _session(other, ended_days_ago=400)

    assert retention_service.run_once()["sessions_deleted"] == 2
    assert _session_ids(team) == set()
    assert _session_ids(other) == {theirs.id}


def test_retention_never_deletes_an_open_or_upcoming_session(seeded_config):
    team = seeded_config["team_id"]
    storage.update_team_fields(team, retention_days=1)
    now = now_utc()
    open_now = _session(team, start=now - timedelta(minutes=30), end=now + timedelta(minutes=30))
    upcoming = _session(team, ended_days_ago=-3)
    long_grace = _session(team, ended_days_ago=2, grace=60 * 24 * 5)

    assert retention_service.run_once()["sessions_deleted"] == 0
    assert _session_ids(team) == {open_now.id, upcoming.id, long_grace.id}


def test_force_closed_session_counts_from_its_scheduled_end(seeded_config):
    team = seeded_config["team_id"]
    storage.update_team_fields(team, retention_days=1)
    # Closed by hand long ago, but scheduled for tomorrow: kept.
    session = _session(
        team, ended_days_ago=-1, closed_at=datetime.now(tz=timezone.utc) - timedelta(days=50)
    )
    assert retention_service.run_once()["sessions_deleted"] == 0
    assert _session_ids(team) == {session.id}


def test_stats_follow_the_deletion(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    storage.update_team_fields(team, retention_days=30)
    old = _session(team, ended_days_ago=60)
    _order(team, old.id)
    assert client.get("/api/cpo/stats", headers=cpo_headers).json()["total_sessions"] == 1

    retention_service.run_once()

    stats = client.get("/api/cpo/stats", headers=cpo_headers).json()
    assert stats["total_sessions"] == 0
    assert stats["distinct_members"] == 0
    assert stats["recent_sessions"] == []


# ---------------------------------------------------------------------------
# The job itself
# ---------------------------------------------------------------------------

def test_job_runs_at_once_and_survives_a_failing_run(seeded_config, monkeypatch):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return {"ips_blanked": 0, "sessions_deleted": 0}

    monkeypatch.setattr(retention_service, "run_once", flaky)
    monkeypatch.setattr(config, "RETENTION_INTERVAL_SECONDS", 0.01)

    async def drive():
        task = asyncio.create_task(retention_service.run_forever())
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(drive())
    assert len(calls) >= 2


def test_app_startup_runs_retention(tmp_storage, seeded_config, monkeypatch):
    """The lifespan starts the job: an old IP is gone once the app is up."""
    from fastapi.testclient import TestClient

    import main

    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=30)
    _order(team, old.id)
    monkeypatch.setattr(db, "run_migrations", lambda: None)
    monkeypatch.setattr("json_migration.migrate_legacy_json_if_needed", lambda: None)

    with TestClient(main.app) as c:
        for _ in range(50):
            if _ips(team, old.id) == [""]:
                break
            c.get("/api/health")
    assert _ips(team, old.id) == [""]


# ---------------------------------------------------------------------------
# C — deleting by hand
# ---------------------------------------------------------------------------

def test_delete_a_closed_session(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    old = _session(team, ended_days_ago=2)
    kept = _session(team, ended_days_ago=3)
    _order(team, old.id)

    assert client.delete(f"/api/cpo/sessions/{old.id}", headers=cpo_headers).status_code == 204

    assert _session_ids(team) == {kept.id}
    assert client.get(f"/api/cpo/sessions/{old.id}/summary", headers=cpo_headers).status_code == 404
    with db.get_engine().begin() as conn:
        assert conn.execute(select(S.orders)).all() == []


def test_delete_a_force_closed_session(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    now = now_utc()
    session = _session(
        team, start=now - timedelta(minutes=30), end=now + timedelta(minutes=30),
        closed_at=datetime.now(tz=timezone.utc),
    )
    assert client.delete(f"/api/cpo/sessions/{session.id}", headers=cpo_headers).status_code == 204


def test_cannot_delete_an_open_or_upcoming_session(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    now = now_utc()
    open_now = _session(team, start=now - timedelta(minutes=30), end=now + timedelta(minutes=30))
    upcoming = _session(team, ended_days_ago=-3)

    for session in (open_now, upcoming):
        r = client.delete(f"/api/cpo/sessions/{session.id}", headers=cpo_headers)
        assert r.status_code == 409
        assert r.json()["code"] == "session_not_closed"
    assert _session_ids(team) == {open_now.id, upcoming.id}


def test_delete_unknown_session_is_404(client, seeded_config, cpo_headers):
    r = client.delete(f"/api/cpo/sessions/{new_id()}", headers=cpo_headers)
    assert r.status_code == 404
    assert r.json()["code"] == "session_not_found"


def test_cannot_delete_another_teams_session(client, seeded_config, cpo_headers):
    other = _other_team()
    theirs = _session(other, ended_days_ago=5)

    assert client.delete(f"/api/cpo/sessions/{theirs.id}", headers=cpo_headers).status_code == 404
    assert _session_ids(other) == {theirs.id}


def test_delete_session_needs_a_login(client, seeded_config):
    session = _session(seeded_config["team_id"], ended_days_ago=5)
    assert client.delete(f"/api/cpo/sessions/{session.id}").status_code == 401
    assert _session_ids(seeded_config["team_id"]) == {session.id}


def test_purge_deletes_closed_sessions_dated_before_the_day(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    older = _session(team, ended_days_ago=40)
    old = _session(team, ended_days_ago=20)
    recent = _session(team, ended_days_ago=5)
    _order(team, older.id)
    cutoff = (now_utc() - timedelta(days=10)).date().isoformat()

    r = client.post("/api/cpo/sessions/purge", json={"before": cutoff}, headers=cpo_headers)

    assert r.status_code == 200
    assert r.json() == {"deleted": 2}
    assert _session_ids(team) == {recent.id}
    assert old.id not in _session_ids(team)


def test_purge_day_is_exclusive(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    session = _session(team, ended_days_ago=20)

    same_day = session.session_date.isoformat()
    r = client.post("/api/cpo/sessions/purge", json={"before": same_day}, headers=cpo_headers)
    assert r.json() == {"deleted": 0}

    next_day = (session.session_date + timedelta(days=1)).isoformat()
    r = client.post("/api/cpo/sessions/purge", json={"before": next_day}, headers=cpo_headers)
    assert r.json() == {"deleted": 1}


def test_purge_with_a_future_day_spares_open_and_upcoming_sessions(client, seeded_config, cpo_headers):
    team = seeded_config["team_id"]
    now = now_utc()
    closed = _session(team, ended_days_ago=1)
    open_now = _session(team, start=now - timedelta(minutes=30), end=now + timedelta(minutes=30))
    upcoming = _session(team, ended_days_ago=-3)

    r = client.post("/api/cpo/sessions/purge", json={"before": "2999-01-01"}, headers=cpo_headers)

    assert r.json() == {"deleted": 1}
    assert _session_ids(team) == {open_now.id, upcoming.id}
    assert closed.id not in _session_ids(team)


def test_purge_only_touches_the_callers_team(client, seeded_config, cpo_headers):
    other = _other_team()
    theirs = _session(other, ended_days_ago=100)

    r = client.post("/api/cpo/sessions/purge", json={"before": "2999-01-01"}, headers=cpo_headers)

    assert r.json() == {"deleted": 0}
    assert _session_ids(other) == {theirs.id}


@pytest.mark.parametrize("body", [{}, {"before": "yesterday"}, {"before": None}])
def test_purge_rejects_a_bad_day(client, seeded_config, cpo_headers, body):
    session = _session(seeded_config["team_id"], ended_days_ago=100)
    assert client.post("/api/cpo/sessions/purge", json=body, headers=cpo_headers).status_code == 422
    assert _session_ids(seeded_config["team_id"]) == {session.id}


def test_purge_needs_a_login(client, seeded_config):
    assert client.post("/api/cpo/sessions/purge", json={"before": "2999-01-01"}).status_code == 401


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------

def test_migration_adds_a_nullable_column_and_keeps_teams(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_PATH", str(tmp_path / "cpo.db"))
    db.dispose_engine()
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0009")
        with db.get_engine().begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO teams (id, team_name, unique_link, created_at) "
                "VALUES ('t1', 'Old team', 'abcdefghijklmnop', '2026-01-01T00:00:00')"
            )
        command.upgrade(cfg, "head")

        columns = {c["name"]: c for c in inspect(db.get_engine()).get_columns("teams")}
        assert columns["retention_days"]["nullable"] is True
        with db.get_engine().begin() as conn:
            row = conn.exec_driver_sql("SELECT team_name, retention_days FROM teams").one()
        assert tuple(row) == ("Old team", None)

        command.downgrade(cfg, "0009")
        assert "retention_days" not in {
            c["name"] for c in inspect(db.get_engine()).get_columns("teams")
        }
    finally:
        db.dispose_engine()
