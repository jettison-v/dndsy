"""Phones askdnd may push to (fft_push_subs; Roadmap item 49, step 6). Only adds.

Revision ID: f3b8c4d6e079
Revises: e2a7b3c5d968
"""

import sqlalchemy as sa
from alembic import op

revision = "f3b8c4d6e079"
down_revision = "e2a7b3c5d968"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fft_push_subs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("endpoint", sa.Text(), nullable=False, unique=True),
        sa.Column("p256dh", sa.String(200), nullable=False),
        sa.Column("auth", sa.String(100), nullable=False),
        sa.Column("device", sa.String(20), nullable=False, server_default="iphone"),
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fails", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_fft_push_subs_workspace_id", "fft_push_subs", ["workspace_id"])
    op.create_index("ix_fft_push_subs_user_id", "fft_push_subs", ["user_id"])


def downgrade() -> None:
    op.drop_table("fft_push_subs")
