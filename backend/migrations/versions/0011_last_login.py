"""Remember when each login last signed in

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-19

"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL = has not signed in since this column exists. There is no login
    # history to backfill from, so every existing account starts out NULL.
    op.add_column("admins", sa.Column("last_login_at", sa.Text(), nullable=True))
    op.add_column("cpos", sa.Column("last_login_at", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("cpos", "last_login_at")
    op.drop_column("admins", "last_login_at")
