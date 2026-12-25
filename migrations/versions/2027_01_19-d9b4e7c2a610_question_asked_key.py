"""Who a review question was asked of, kept with it (issue 450).

Revision ID: d9b4e7c2a610
Revises: c3e8f1a5b7d2
"""

import sqlalchemy as sa
from alembic import op

revision = "d9b4e7c2a610"
down_revision = "c3e8f1a5b7d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("corrections", sa.Column("asked_key", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("corrections", "asked_key")
