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

# Everyone at each table and every name they go by, as review.at_table has them: the one account a name could mean gets it, by a name of its own
FILL = r"""
WITH names AS (
    SELECT m.campaign_id, 'u' || u.id AS person, u.id AS user_id, n.name, n.own FROM campaign_members m JOIN users u ON u.id = m.user_id
           JOIN campaigns c ON c.id = m.campaign_id
           CROSS JOIN LATERAL (VALUES (u.name, true), (u.email, true), (CASE WHEN m.role = 'dm' THEN c.dm_name END, false)) AS n(name, own)
     WHERE m.left_on IS NULL
    UNION ALL
    SELECT cc.campaign_id, coalesce('u' || u.id, 'c' || ch.id), u.id, n.name, n.own FROM campaign_characters cc JOIN characters ch ON ch.id = cc.character_id
           LEFT JOIN users u ON u.id = ch.owner_id CROSS JOIN LATERAL (VALUES (u.name, true), (u.email, true), (ch.player_name, false)) AS n(name, own)
     WHERE cc.left_on IS NULL
    UNION ALL
    SELECT c.id, 'dm', NULL, c.dm_name, false FROM campaigns c
     WHERE NOT EXISTS (SELECT 1 FROM campaign_members m WHERE m.campaign_id = c.id AND m.role = 'dm' AND m.left_on IS NULL)
), tidy AS (
    SELECT campaign_id, person, user_id, own, lower(regexp_replace(trim(name), '\s+', ' ', 'g')) AS name FROM names WHERE trim(name) <> ''
), meant AS (
    SELECT c.id, min(t.user_id) AS user_id FROM corrections c JOIN tidy t ON t.campaign_id = c.campaign_id
     WHERE c.kind = 'ask' AND lower(regexp_replace(trim(c.asked_of), '\s+', ' ', 'g')) IN (t.name, split_part(t.name, ' ', 1))
     GROUP BY c.id HAVING count(DISTINCT t.person) = 1 AND bool_or(t.own)
)
UPDATE corrections SET asked_user_id = meant.user_id FROM meant WHERE meant.id = corrections.id AND meant.user_id IS NOT NULL
"""


def upgrade() -> None:
    op.add_column("corrections", sa.Column("asked_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.execute(FILL)


def downgrade() -> None:
    op.drop_column("corrections", "asked_user_id")
