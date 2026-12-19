"""Data retention: a team can have its old sessions deleted automatically

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19

"""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL = keep everything, which is what every existing team gets: an
    # update never starts deleting data nobody asked it to delete.
    op.add_column("teams", sa.Column("retention_days", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("teams", "retention_days")
