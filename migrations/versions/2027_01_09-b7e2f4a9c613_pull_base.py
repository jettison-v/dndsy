"""A pull request's base branch (issue 248: one merged into a stacked branch or staging was marked live at the next
deploy; only one merged into main is inside askdnd.ai's version).

Revision ID: b7e2f4a9c613
Revises: a4c9d5e7f180
Create Date: 2027-01-09
"""

import sqlalchemy as sa
from alembic import op

revision = "b7e2f4a9c613"
down_revision = "a4c9d5e7f180"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_pulls", sa.Column("base", sa.String(200), nullable=False, server_default="main"))


def downgrade() -> None:
    op.drop_column("fft_pulls", "base")
