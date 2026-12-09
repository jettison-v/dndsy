"""When D&D Beyond answered a batch's writes as saved (Roadmap item 19, step 105; extension 0.15.0): the change's ↻ mark
clears then, about a second, while the read-back goes on as before (app/ddb_bridge.py `written`). Adds a column only.

Revision ID: c3e8f1a5b7d2
Revises: a7c4e2d9f031
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "c3e8f1a5b7d2"
down_revision = "a7c4e2d9f031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bridge_batches", sa.Column("written_at", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("bridge_batches", "written_at")
