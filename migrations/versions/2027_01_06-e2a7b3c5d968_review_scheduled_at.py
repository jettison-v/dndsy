"""When a review's schedule was last switched on (fft_reviews.scheduled_at; issue 183): a slot from before it is never
caught up. Only adds.

Revision ID: e2a7b3c5d968
Revises: d1f6a2c4e857
"""

import sqlalchemy as sa
from alembic import op

revision = "e2a7b3c5d968"
down_revision = "d1f6a2c4e857"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_reviews", sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("fft_reviews", "scheduled_at")
