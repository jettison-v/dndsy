"""A line's way to and from Workshop Vibes (Roadmap item 14, step 7; the review of PR 616): a sender's line held, sent or
refused (with why) and its Does it work now? answer, and a line written back keyed by Workshop Vibes' name for it, each
on its own row (they were one shared settings row, read and written whole). Adds a column only.

Revision ID: f4c8a1d6e927
Revises: e3b7c9d2f415
Create Date: 2027-01-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "f4c8a1d6e927"
down_revision = "e3b7c9d2f415"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_lines", sa.Column("context", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))


def downgrade() -> None:
    op.drop_column("fft_lines", "context")
