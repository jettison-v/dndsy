"""Gifts (Roadmap item 19, steps 102 and 103; app/gifts.py): Aid's +5 to a character's Hit Point maximum and a homebrew
item from DM Tools, each waiting for the character's player until taken onto their D&D Beyond sheet, then on until it
ends (Aid: what it added, taken off again exactly). A new table only.

Revision ID: a7c4e2d9f031
Revises: b97ac5387765
Create Date: 2026-12-08 21:10:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a7c4e2d9f031'
down_revision: str | Sequence[str] | None = 'b97ac5387765'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('gifts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('character_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('state', sa.String(length=12), server_default='waiting', nullable=False),
    sa.Column('from_character_id', sa.Integer(), nullable=True),
    sa.Column('from_name', sa.String(length=200), server_default='', nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['character_id'], ['characters.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['from_character_id'], ['characters.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_gifts_campaign_id'), 'gifts', ['campaign_id'], unique=False)
    op.create_index(op.f('ix_gifts_character_id'), 'gifts', ['character_id'], unique=False)
    op.create_index(op.f('ix_gifts_state'), 'gifts', ['state'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_gifts_state'), table_name='gifts')
    op.drop_index(op.f('ix_gifts_character_id'), table_name='gifts')
    op.drop_index(op.f('ix_gifts_campaign_id'), table_name='gifts')
    op.drop_table('gifts')
