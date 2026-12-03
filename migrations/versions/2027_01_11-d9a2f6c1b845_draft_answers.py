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
    # Piece 3: a reply in a thread; the mockup version a pinned comment or a pick was made on; each version sent
    op.add_column("fft_additions", sa.Column("reply_to", sa.Integer(), sa.ForeignKey("fft_additions.id", ondelete="CASCADE"), nullable=True))
    op.add_column("fft_doc_comments", sa.Column("doc_version", sa.Integer(), nullable=True))
    op.add_column("fft_questions", sa.Column("picked_version", sa.Integer(), nullable=True))
    op.create_table("fft_doc_versions",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("doc", sa.String(300), nullable=False, index=True),
                    sa.Column("n", sa.Integer(), nullable=False),
                    sa.Column("digest", sa.String(64), nullable=False),
                    sa.Column("body", sa.LargeBinary(), nullable=True),
                    sa.Column("sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
                    sa.Column("workspace_id", sa.Integer(), nullable=False, server_default="1", index=True),
                    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
                    sa.UniqueConstraint("doc", "n"))


def downgrade() -> None:
    op.drop_table("fft_doc_versions")
    op.drop_column("fft_questions", "picked_version")
    op.drop_column("fft_doc_comments", "doc_version")
    op.drop_column("fft_additions", "reply_to")
    op.drop_column("fft_items", "review_at")
    op.drop_column("fft_questions", "draft_picks")
    op.drop_column("fft_questions", "draft_at")
    op.drop_column("fft_questions", "draft_text")
    op.drop_column("fft_questions", "draft_choice")
