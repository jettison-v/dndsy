"""A draft's notes on its mockup kept apart from its words at the decision's foot (the review of #613: the two shared
draft_text, so re-saving the picks with empty notes kept the old notes, answering at the foot overwrote the picks'
notes, and the foot showed the notes as a picked Something else…).

Revision ID: e3b7c9d2f415
Revises: d9a2f6c1b845
Create Date: 2027-01-12
"""

import sqlalchemy as sa
from alembic import op

revision = "e3b7c9d2f415"
down_revision = "d9a2f6c1b845"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_questions", sa.Column("draft_notes", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("fft_questions", "draft_notes")
