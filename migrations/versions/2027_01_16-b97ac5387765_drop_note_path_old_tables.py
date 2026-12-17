"""The note path's 11 old tables go (Roadmap item 64, step 3's second pull request; Brett's yes, Dec 8): fft_notes,
fft_lines, fft_pictures, fft_issues, fft_ideas, fft_note_issues, fft_events, fft_keys, fft_items, fft_areas and fft_tries.
Pull request #628 (merge commit 440a004, migration 09e1f7f7de7c) copied every row a note's sender may read into the note
path's own tables (sent_notes, note_issues, sent_note_lines, sent_note_pictures, note_events, api_keys) and moved every
read there; the catch-up that copied what an older copy of askdnd wrote during that deploy goes with this change. A copy
of all 11 is kept 90 days beside the nightly backups (v2/backups/keep/note-path-tables-2026-12-05.json.gz, app/backup.py
`kept_copy`). No table that stays points at them. fft_issues and fft_tries point at each other, so that link goes first.
Undone, the tables come back empty (their rows are in the kept copy), and undoing 09e1f7f7de7c after it copies the new
tables' rows back into them, as it did before.

Revision ID: b97ac5387765
Revises: 09e1f7f7de7c
Create Date: 2026-12-08 13:29:38.292434

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'b97ac5387765'
down_revision: str | Sequence[str] | None = '09e1f7f7de7c'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")  # (a lock held on an old table fails the deploy in 10 seconds, never hangs it: the independent review of #635)
    op.drop_constraint("fft_issues_origin_try_fkey", "fft_issues", type_="foreignkey")  # removal: 440a004 (#628, the link between two tables that go)
    op.drop_table("fft_pictures")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_note_issues")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_lines")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_notes")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_events")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_keys")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_tries")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_issues")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_ideas")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_areas")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)
    op.drop_table("fft_items")  # removal: 440a004 (#628, Roadmap item 64 step 3, moved the note path to its own tables)


def downgrade() -> None:
    op.create_table('fft_items',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('title', sa.VARCHAR(length=120), autoincrement=False, nullable=False),
    sa.Column('place', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('section', sa.VARCHAR(length=10), server_default=sa.text("'next'::character varying"), autoincrement=False, nullable=False),
    sa.Column('standing', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('next_step', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('next_whose', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('why', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('size', sa.VARCHAR(length=2), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('status', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('shipped_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('result', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('queue_place', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('held', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('why_from', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('scope_asked_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('review_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_items_pkey'))
    )
    op.create_index(op.f('ix_fft_items_workspace_id'), 'fft_items', ['workspace_id'], unique=False)
    op.create_table('fft_areas',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('title', sa.VARCHAR(length=80), autoincrement=False, nullable=False),
    sa.Column('place', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('round_no', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('lock_owner', sa.VARCHAR(length=60), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('lock_until', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('archived', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('key', sa.VARCHAR(length=20), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('lane', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('lane_by', sa.VARCHAR(length=80), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('lane_why', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('careful_until', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('held', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('queue_place', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('mini_wanted_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('mini_why', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('mini_ran_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_areas_item_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_areas_pkey'))
    )
    op.create_index(op.f('ix_fft_areas_workspace_id'), 'fft_areas', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_areas_key'), 'fft_areas', ['key'], unique=False)
    op.create_index(op.f('ix_fft_areas_item_id'), 'fft_areas', ['item_id'], unique=False)
    op.create_table('fft_ideas',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('title', sa.VARCHAR(length=120), autoincrement=False, nullable=False),
    sa.Column('state', sa.VARCHAR(length=12), server_default=sa.text("'new'::character varying"), autoincrement=False, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('reason', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_ideas_item_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_ideas_pkey'))
    )
    op.create_index(op.f('ix_fft_ideas_workspace_id'), 'fft_ideas', ['workspace_id'], unique=False)
    op.create_table('fft_issues',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('title', sa.VARCHAR(length=120), autoincrement=False, nullable=False),
    sa.Column('state', sa.VARCHAR(length=10), server_default=sa.text("'to_fix'::character varying"), autoincrement=False, nullable=False),
    sa.Column('close_reason', sa.VARCHAR(length=12), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('close_words', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('same_as_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('reopened', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('pr', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('fixed_in', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('from_player', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('origin_try_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('confirm_by', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('confirm_since', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('feature', sa.VARCHAR(length=20), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('kind', sa.VARCHAR(length=12), server_default=sa.text("'fix'::character varying"), autoincrement=False, nullable=False),
    sa.Column('source', sa.VARCHAR(length=16), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_issues_area_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['confirm_by'], ['users.id'], name=op.f('fft_issues_confirm_by_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['same_as_id'], ['fft_issues.id'], name=op.f('fft_issues_same_as_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_issues_pkey'))
    )
    op.create_index(op.f('ix_fft_issues_workspace_id'), 'fft_issues', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_issues_state'), 'fft_issues', ['state'], unique=False)
    op.create_index(op.f('ix_fft_issues_feature'), 'fft_issues', ['feature'], unique=False)
    op.create_index(op.f('ix_fft_issues_area_id'), 'fft_issues', ['area_id'], unique=False)
    op.create_table('fft_tries',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('check_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('version', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('actor', sa.VARCHAR(length=10), server_default=sa.text("'person'::character varying"), autoincrement=False, nullable=False),
    sa.Column('device', sa.VARCHAR(length=12), server_default=sa.text("'laptop'::character varying"), autoincrement=False, nullable=False),
    sa.Column('where', sa.VARCHAR(length=10), server_default=sa.text("'live'::character varying"), autoincrement=False, nullable=False),
    sa.Column('app_version', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('result', sa.VARCHAR(length=8), autoincrement=False, nullable=False),
    sa.Column('cant_kind', sa.VARCHAR(length=8), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('blocked_by', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('why', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('replaces_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('replaced', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('round_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['blocked_by'], ['fft_issues.id'], name=op.f('fft_tries_blocked_by_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['replaces_id'], ['fft_tries.id'], name=op.f('fft_tries_replaces_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_tries_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_tries_pkey'))
    )
    op.create_index(op.f('ix_fft_tries_workspace_id'), 'fft_tries', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_tries_check_id'), 'fft_tries', ['check_id'], unique=False)
    op.create_foreign_key(op.f('fft_issues_origin_try_fkey'), 'fft_issues', 'fft_tries', ['origin_try_id'], ['id'], ondelete='SET NULL')
    op.create_table('fft_notes',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('first_name', sa.VARCHAR(length=60), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('role', sa.VARCHAR(length=12), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('kind', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('text', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('url', sa.VARCHAR(length=1000), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('page', sa.VARCHAR(length=120), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('context', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('html', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('state', sa.VARCHAR(length=10), server_default=sa.text("'waiting'::character varying"), autoincrement=False, nullable=False),
    sa.Column('filed_as', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('idea_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('try_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('seen', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('told', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('staging', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['idea_id'], ['fft_ideas.id'], name=op.f('fft_notes_idea_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_notes_issue_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['try_id'], ['fft_tries.id'], name=op.f('fft_notes_try_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_notes_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_notes_pkey'))
    )
    op.create_index(op.f('ix_fft_notes_workspace_id'), 'fft_notes', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_notes_user_id'), 'fft_notes', ['user_id'], unique=False)
    op.create_index(op.f('ix_fft_notes_state'), 'fft_notes', ['state'], unique=False)
    op.create_index(op.f('ix_fft_notes_issue_id'), 'fft_notes', ['issue_id'], unique=False)
    op.create_table('fft_note_issues',
    sa.Column('note_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_note_issues_issue_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['fft_notes.id'], name=op.f('fft_note_issues_note_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('note_id', 'issue_id', name=op.f('fft_note_issues_pkey'))
    )
    op.create_index(op.f('ix_fft_note_issues_issue_id'), 'fft_note_issues', ['issue_id'], unique=False)
    op.create_table('fft_lines',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('note_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('who', sa.VARCHAR(length=10), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('to', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('text', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('approved', sa.BOOLEAN(), server_default=sa.text('true'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('context', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_lines_issue_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['fft_notes.id'], name=op.f('fft_lines_note_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_lines_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_lines_pkey'))
    )
    op.create_index(op.f('ix_fft_lines_workspace_id'), 'fft_lines', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_lines_note_id'), 'fft_lines', ['note_id'], unique=False)
    op.create_index(op.f('ix_fft_lines_issue_id'), 'fft_lines', ['issue_id'], unique=False)
    op.create_table('fft_pictures',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('note_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('line_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('kind', sa.VARCHAR(length=10), server_default=sa.text("'page'::character varying"), autoincrement=False, nullable=False),
    sa.Column('key', sa.VARCHAR(length=200), autoincrement=False, nullable=False),
    sa.Column('safe_key', sa.VARCHAR(length=200), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['key'], ['stored_files.key'], name=op.f('fft_pictures_key_fkey')),
    sa.ForeignKeyConstraint(['line_id'], ['fft_lines.id'], name=op.f('fft_pictures_line_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['fft_notes.id'], name=op.f('fft_pictures_note_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['safe_key'], ['stored_files.key'], name=op.f('fft_pictures_safe_key_fkey')),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_pictures_pkey'))
    )
    op.create_index(op.f('ix_fft_pictures_workspace_id'), 'fft_pictures', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_pictures_note_id'), 'fft_pictures', ['note_id'], unique=False)
    op.create_index(op.f('ix_fft_pictures_line_id'), 'fft_pictures', ['line_id'], unique=False)
    op.create_table('fft_events',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('clock_timestamp()'), autoincrement=False, nullable=False),
    sa.Column('actor', sa.VARCHAR(length=40), autoincrement=False, nullable=False),
    sa.Column('kind', sa.VARCHAR(length=30), autoincrement=False, nullable=False),
    sa.Column('thing', sa.VARCHAR(length=10), autoincrement=False, nullable=False),
    sa.Column('thing_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_events_pkey'))
    )
    op.create_index(op.f('ix_fft_events_workspace_id'), 'fft_events', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_events_thing_id'), 'fft_events', ['thing_id'], unique=False)
    op.create_index(op.f('ix_fft_events_kind'), 'fft_events', ['kind'], unique=False)
    op.create_index(op.f('ix_fft_events_at'), 'fft_events', ['at'], unique=False)
    op.create_index(op.f('ix_fft_events_area_id'), 'fft_events', ['area_id'], unique=False)
    op.create_table('fft_keys',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('name', sa.VARCHAR(length=60), autoincrement=False, nullable=False),
    sa.Column('key_hash', sa.VARCHAR(length=64), autoincrement=False, nullable=False),
    sa.Column('actor', sa.VARCHAR(length=20), autoincrement=False, nullable=False),
    sa.Column('scopes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('revoked', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_keys_pkey')),
    sa.UniqueConstraint('key_hash', name=op.f('fft_keys_key_hash_key'))
    )
    op.create_index(op.f('ix_fft_keys_workspace_id'), 'fft_keys', ['workspace_id'], unique=False)
