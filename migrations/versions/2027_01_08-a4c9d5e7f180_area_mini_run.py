"""A plan's Mac Mini run, owed before its pull request merges (fft_areas.mini_*; issue 199). Only adds.

Revision ID: a4c9d5e7f180
Revises: f3b8c4d6e079
"""

import sqlalchemy as sa
from alembic import op

revision = "a4c9d5e7f180"
down_revision = "f3b8c4d6e079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_areas", sa.Column("mini_wanted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fft_areas", sa.Column("mini_why", sa.String(300), nullable=False, server_default=""))
    op.add_column("fft_areas", sa.Column("mini_ran_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("fft_areas", "mini_ran_at")
    op.drop_column("fft_areas", "mini_why")
    op.drop_column("fft_areas", "mini_wanted_at")
