"""Multi-menu sessions: a team can opt into serving several menus per session

Revision ID: 0009
Revises: 0008
Create Date: 2026-09-21

"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

# SQLite cannot drop a column with a foreign key without a batch rebuild (see
# 0003/0006). copy_from describes the table's current shape explicitly.
_sessions_v8 = sa.Table(
    "sessions", sa.MetaData(),
    sa.Column("id", sa.Text(), primary_key=True),
    sa.Column("team_id", sa.Text(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("team_name", sa.Text(), nullable=False),
    sa.Column("session_date", sa.Text(), nullable=False),
    sa.Column("start_time", sa.Text(), nullable=False),
    sa.Column("end_time", sa.Text(), nullable=False),
    sa.Column("grace_period_minutes", sa.Integer(), nullable=False, server_default="2"),
    sa.Column("created_at", sa.Text(), nullable=False),
    sa.Column("closed_at", sa.Text(), nullable=True),
    sa.Column("menu_id", sa.Text(), sa.ForeignKey("menus.id", ondelete="SET NULL"), nullable=True),
    sa.CheckConstraint("grace_period_minutes >= 0", name="ck_sessions_grace_min"),
)

_sessions_v9 = sa.Table(
    "sessions", sa.MetaData(),
    sa.Column("id", sa.Text(), primary_key=True),
    sa.Column("team_id", sa.Text(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("team_name", sa.Text(), nullable=False),
    sa.Column("session_date", sa.Text(), nullable=False),
    sa.Column("start_time", sa.Text(), nullable=False),
    sa.Column("end_time", sa.Text(), nullable=False),
    sa.Column("grace_period_minutes", sa.Integer(), nullable=False, server_default="2"),
    sa.Column("created_at", sa.Text(), nullable=False),
    sa.Column("closed_at", sa.Text(), nullable=True),
    sa.CheckConstraint("grace_period_minutes >= 0", name="ck_sessions_grace_min"),
)


def upgrade() -> None:
    # Off by default — every existing team keeps today's single-menu
    # behavior until a CPO opts in from settings.
    op.add_column(
        "teams",
        sa.Column("allow_multiple_menus", sa.Integer(), nullable=False, server_default="0"),
    )

    # The menus a session serves — replaces sessions.menu_id (a single FK)
    # with a join table, so a single-menu session (still the common case)
    # just gets one row and there is exactly one code path either way.
    op.create_table(
        "session_menus",
        sa.Column("session_id", sa.Text(), sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("menu_id", sa.Text(), sa.ForeignKey("menus.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_index("ix_session_menus_menu", "session_menus", ["menu_id"])

    # Every existing session was served from exactly one menu.
    op.execute(
        "INSERT INTO session_menus (session_id, menu_id) "
        "SELECT id, menu_id FROM sessions WHERE menu_id IS NOT NULL"
    )

    # Order-time snapshot of the menu a pizza came from — same idea as the
    # existing pizza_name/pizza_price snapshot columns, so per-menu history
    # (stats, the split pizzeria summary) survives a menu being renamed or
    # deleted later. No FK, deliberately, for the same reason.
    op.add_column("orders", sa.Column("menu_id", sa.Text(), nullable=True))
    op.add_column("orders", sa.Column("menu_name", sa.Text(), nullable=True))
    op.execute(
        "UPDATE orders SET "
        "menu_id = (SELECT menu_id FROM sessions WHERE sessions.id = orders.session_id), "
        "menu_name = (SELECT m.name FROM sessions s JOIN menus m ON m.id = s.menu_id "
        "             WHERE s.id = orders.session_id)"
    )

    with op.batch_alter_table("sessions", copy_from=_sessions_v8) as batch:
        batch.drop_column("menu_id")
    # The batch rebuild drops every index on the table along with it (see
    # 0006) — re-add the one sessions still needs.
    op.create_index("ix_sessions_team_created", "sessions", ["team_id", "created_at"])


def downgrade() -> None:
    with op.batch_alter_table("sessions", copy_from=_sessions_v9) as batch:
        batch.add_column(sa.Column("menu_id", sa.Text(), nullable=True))
        batch.create_foreign_key(
            "fk_sessions_menu", "menus", ["menu_id"], ["id"], ondelete="SET NULL"
        )
    # Lossy for a genuinely multi-menu session: only one menu survives the
    # trip back, picked arbitrarily but deterministically (lowest rowid).
    op.execute(
        "UPDATE sessions SET menu_id = ("
        "  SELECT sm.menu_id FROM session_menus sm "
        "  WHERE sm.session_id = sessions.id ORDER BY sm.rowid LIMIT 1"
        ")"
    )
    # The batch rebuild drops every index on the table along with it.
    op.create_index("ix_sessions_team_created", "sessions", ["team_id", "created_at"])

    op.drop_column("orders", "menu_name")
    op.drop_column("orders", "menu_id")

    op.drop_index("ix_session_menus_menu", table_name="session_menus")
    op.drop_table("session_menus")

    op.drop_column("teams", "allow_multiple_menus")
