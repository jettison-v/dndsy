"""A draft answer to a decision (Roadmap item 55, piece 2, Brett's picks 1A and 2A: a review, GitHub's way): while a
review is open on its item, an answer waits as a draft only Brett sees, sent with the review.

Revision ID: d9a2f6c1b845
Revises: c5d8e1f2a734
Create Date: 2027-01-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d9a2f6c1b845"
down_revision = "c5d8e1f2a734"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_questions", sa.Column("draft_choice", sa.Integer(), nullable=True))
    op.add_column("fft_questions", sa.Column("draft_text", sa.Text(), nullable=False, server_default=""))
    op.add_column("fft_questions", sa.Column("draft_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fft_questions", sa.Column("draft_picks", postgresql.JSONB(), nullable=False, server_default="[]"))  # (picks on its mockup, as a draft)
    op.add_column("fft_items", sa.Column("review_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("fft_items", "review_at")
    op.drop_column("fft_questions", "draft_picks")
    op.drop_column("fft_questions", "draft_at")
    op.drop_column("fft_questions", "draft_text")
    op.drop_column("fft_questions", "draft_choice")
