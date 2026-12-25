"""A review question keeps the account it was asked of (issue 450). Adds a column, and fills it for the questions waiting
now where the name they were asked by means exactly one account at that table; a reviewer answers the others.

Revision ID: d9b4e7c2a610
Revises: c3e8f1a5b7d2
"""

import sqlalchemy as sa
from alembic import op

revision = "d9b4e7c2a610"
down_revision = "c3e8f1a5b7d2"
branch_labels = None
depends_on = None

FILL = """
WITH people AS (
    SELECT campaign_id, user_id FROM campaign_members WHERE left_on IS NULL
    UNION SELECT cc.campaign_id, ch.owner_id FROM campaign_characters cc JOIN characters ch ON ch.id = cc.character_id
          WHERE cc.left_on IS NULL AND ch.owner_id IS NOT NULL
), meant AS (
    SELECT c.id, min(u.id) AS user_id FROM corrections c
    JOIN people p ON p.campaign_id = c.campaign_id JOIN users u ON u.id = p.user_id
    WHERE c.kind = 'ask' AND lower(trim(c.asked_of)) IN (lower(u.email), lower(trim(u.name)), lower(split_part(trim(u.name), ' ', 1)))
      AND NOT EXISTS (SELECT 1 FROM campaign_characters cc JOIN characters ch ON ch.id = cc.character_id
                      WHERE cc.campaign_id = c.campaign_id AND cc.left_on IS NULL AND ch.owner_id IS NULL
                        AND lower(trim(ch.player_name)) = lower(trim(c.asked_of)))
    GROUP BY c.id HAVING count(*) = 1
)
UPDATE corrections SET asked_user_id = meant.user_id FROM meant WHERE meant.id = corrections.id
"""


def upgrade() -> None:
    op.add_column("corrections", sa.Column("asked_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.execute(FILL)


def downgrade() -> None:
    op.drop_column("corrections", "asked_user_id")
