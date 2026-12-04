"""The 23 Workshop tables nothing in askdnd reads any more go (Roadmap item 64, step 2; Brett's yes, Dec 3). Pull
request #620 (merge commit 32db2bf) stopped every use of them; a copy of each is kept 90 days beside the nightly backups
(v2/backups/keep/, app/backup.py `workshop_copy`). fft_tries stays (the note path's, step 3): its links to the checks
and rounds go first and its numbers stay. Undone, the tables come back empty (their rows are in the kept copy), and
fft_tries' two links come back unchecked (NOT VALID), since its rows name checks and rounds the empty tables haven't
(the independent review, Dec 4).

Revision ID: 1ec9037678e7
Revises: f4c8a1d6e927
Create Date: 2026-12-03 19:54:04.091123

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '1ec9037678e7'
down_revision: str | Sequence[str] | None = 'f4c8a1d6e927'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("fft_tries_round_id_fkey", "fft_tries", type_="foreignkey")
    op.drop_constraint("fft_tries_check_id_fkey", "fft_tries", type_="foreignkey")
    op.drop_table("fft_additions")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_chats")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_check_issues")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_check_versions")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_check_waits")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_doc_comments")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_doc_versions")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_listeners")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_local_tries")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_pulls")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_push_subs")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_review_runs")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_reviews")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_rounds")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_scopes")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_seen")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_sent_docs")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_sent_files")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_steps")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_try_issues")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_usage_readings")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_checks")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)
    op.drop_table("fft_questions")  # removal: 32db2bf (#620, Roadmap item 64 step 1, stopped using it)


def downgrade() -> None:
    op.create_table('fft_questions',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('about', sa.VARCHAR(length=10), autoincrement=False, nullable=False),
    sa.Column('about_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('doc_path', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('doc_version', sa.VARCHAR(length=20), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('text', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('choices', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('mine', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('answer_choice', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('answer_text', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('answered_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('answered_by', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('picks', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('from_scope', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('draft_choice', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('draft_text', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('draft_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('draft_picks', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('picked_version', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('draft_notes', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['answered_by'], ['users.id'], name=op.f('fft_questions_answered_by_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_questions_item_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_questions_pkey'))
    )
    op.create_index(op.f('ix_fft_questions_workspace_id'), 'fft_questions', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_questions_item_id'), 'fft_questions', ['item_id'], unique=False)
    op.create_table('fft_checks',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('title', sa.VARCHAR(length=160), autoincrement=False, nullable=False),
    sa.Column('version', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('devices', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text('\'["laptop"]\'::jsonb'), autoincrement=False, nullable=False),
    sa.Column('minutes', sa.INTEGER(), server_default=sa.text('2'), autoincrement=False, nullable=False),
    sa.Column('place', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('as_character', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('makes', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('retired', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('preflight', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('asks', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('people', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_checks_area_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['as_character'], ['characters.id'], name=op.f('fft_checks_as_character_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_checks_pkey'))
    )
    op.create_index(op.f('ix_fft_checks_workspace_id'), 'fft_checks', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_checks_area_id'), 'fft_checks', ['area_id'], unique=False)
    op.create_table('fft_usage_readings',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('five_hour', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('week', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('extra_spent', sa.DOUBLE_PRECISION(precision=53), server_default=sa.text("'0'::double precision"), autoincrement=False, nullable=False),
    sa.Column('extra_limit', sa.DOUBLE_PRECISION(precision=53), autoincrement=False, nullable=True),
    sa.Column('five_resets_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('week_resets_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('owner', sa.VARCHAR(length=60), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('verdict', sa.VARCHAR(length=8), server_default=sa.text("'go'::character varying"), autoincrement=False, nullable=False),
    sa.Column('why', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_usage_readings_pkey'))
    )
    op.create_index(op.f('ix_fft_usage_readings_workspace_id'), 'fft_usage_readings', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_usage_readings_item_id'), 'fft_usage_readings', ['item_id'], unique=False)
    op.create_index(op.f('ix_fft_usage_readings_area_id'), 'fft_usage_readings', ['area_id'], unique=False)
    op.create_table('fft_try_issues',
    sa.Column('try_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('blocking', sa.BOOLEAN(), server_default=sa.text('true'), autoincrement=False, nullable=False),
    sa.Column('how', sa.VARCHAR(length=6), server_default=sa.text("'new'::character varying"), autoincrement=False, nullable=False),
    sa.Column('stops_round', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_try_issues_issue_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['try_id'], ['fft_tries.id'], name=op.f('fft_try_issues_try_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('try_id', 'issue_id', name=op.f('fft_try_issues_pkey'))
    )
    op.create_table('fft_steps',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('place', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('whose', sa.VARCHAR(length=10), server_default=sa.text("'claude'::character varying"), autoincrement=False, nullable=False),
    sa.Column('text', sa.VARCHAR(length=200), autoincrement=False, nullable=False),
    sa.Column('done_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_steps_item_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_steps_pkey'))
    )
    op.create_index(op.f('ix_fft_steps_workspace_id'), 'fft_steps', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_steps_item_id'), 'fft_steps', ['item_id'], unique=False)
    op.create_table('fft_sent_files',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('path', sa.VARCHAR(length=300), autoincrement=False, nullable=False),
    sa.Column('body', postgresql.BYTEA(), autoincrement=False, nullable=False),
    sa.Column('digest', sa.VARCHAR(length=64), autoincrement=False, nullable=False),
    sa.Column('sent_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_sent_files_pkey')),
    sa.UniqueConstraint('path', name=op.f('fft_sent_files_path_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_sent_files_workspace_id'), 'fft_sent_files', ['workspace_id'], unique=False)
    op.create_table('fft_sent_docs',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('source', sa.VARCHAR(length=300), autoincrement=False, nullable=False),
    sa.Column('entry', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=False),
    sa.Column('sent_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_sent_docs_pkey')),
    sa.UniqueConstraint('source', name=op.f('fft_sent_docs_source_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_sent_docs_workspace_id'), 'fft_sent_docs', ['workspace_id'], unique=False)
    op.create_table('fft_seen',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_seen_issue_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_seen_user_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_seen_pkey')),
    sa.UniqueConstraint('user_id', 'issue_id', name=op.f('fft_seen_user_id_issue_id_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_seen_issue_id'), 'fft_seen', ['issue_id'], unique=False)
    op.create_table('fft_scopes',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('version', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('what', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('inside', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('not_now', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('questions', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('changed', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('actor', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('agreed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('agreed_by', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('changes_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('suggested', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['agreed_by'], ['users.id'], name=op.f('fft_scopes_agreed_by_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_scopes_item_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_scopes_pkey'))
    )
    op.create_index(op.f('ix_fft_scopes_workspace_id'), 'fft_scopes', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_scopes_item_id'), 'fft_scopes', ['item_id'], unique=False)
    op.create_table('fft_rounds',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('last_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('ended_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('holds', sa.BOOLEAN(), server_default=sa.text('true'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_rounds_area_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_rounds_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_rounds_pkey'))
    )
    op.create_index(op.f('ix_fft_rounds_workspace_id'), 'fft_rounds', ['workspace_id'], unique=False)
    op.create_table('fft_reviews',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('key', sa.VARCHAR(length=40), autoincrement=False, nullable=False),
    sa.Column('cadence', sa.VARCHAR(length=12), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('scheduled', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('scheduled_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_reviews_pkey')),
    sa.UniqueConstraint('workspace_id', 'key', name=op.f('fft_reviews_workspace_id_key_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_reviews_workspace_id'), 'fft_reviews', ['workspace_id'], unique=False)
    op.create_table('fft_review_runs',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('review', sa.VARCHAR(length=40), autoincrement=False, nullable=False),
    sa.Column('how', sa.VARCHAR(length=10), server_default=sa.text("'asked'::character varying"), autoincrement=False, nullable=False),
    sa.Column('asked_by', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('state', sa.VARCHAR(length=10), server_default=sa.text("'asked'::character varying"), autoincrement=False, nullable=False),
    sa.Column('inputs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('doing', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('question_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('why', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('started_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('ended_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_review_runs_pkey'))
    )
    op.create_index(op.f('ix_fft_review_runs_workspace_id'), 'fft_review_runs', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_review_runs_state'), 'fft_review_runs', ['state'], unique=False)
    op.create_index(op.f('ix_fft_review_runs_review'), 'fft_review_runs', ['review'], unique=False)
    op.create_table('fft_push_subs',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('endpoint', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('p256dh', sa.VARCHAR(length=200), autoincrement=False, nullable=False),
    sa.Column('auth', sa.VARCHAR(length=100), autoincrement=False, nullable=False),
    sa.Column('device', sa.VARCHAR(length=20), server_default=sa.text("'iphone'::character varying"), autoincrement=False, nullable=False),
    sa.Column('last_ok_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('fails', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_push_subs_user_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_push_subs_pkey')),
    sa.UniqueConstraint('endpoint', name=op.f('fft_push_subs_endpoint_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_push_subs_workspace_id'), 'fft_push_subs', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_push_subs_user_id'), 'fft_push_subs', ['user_id'], unique=False)
    op.create_table('fft_pulls',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('number', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('title', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('branch', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('by_bot', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('state', sa.VARCHAR(length=10), server_default=sa.text("'open'::character varying"), autoincrement=False, nullable=False),
    sa.Column('tests', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('merge_state', sa.VARCHAR(length=12), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('auto_merge', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('head', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('updated_by_askdnd_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('reported_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('closed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('merge_commit', sa.VARCHAR(length=40), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('live_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('unclaimed', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('base', sa.VARCHAR(length=200), server_default=sa.text("'main'::character varying"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_pulls_area_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_pulls_issue_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_pulls_item_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_pulls_pkey')),
    sa.UniqueConstraint('number', name=op.f('fft_pulls_number_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_pulls_workspace_id'), 'fft_pulls', ['workspace_id'], unique=False)
    op.create_table('fft_local_tries',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('title', sa.VARCHAR(length=120), autoincrement=False, nullable=False),
    sa.Column('pr', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('changed', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('look_at', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('path', sa.VARCHAR(length=300), server_default=sa.text("'/'::character varying"), autoincrement=False, nullable=False),
    sa.Column('answer', sa.VARCHAR(length=8), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('words', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('answered_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_local_tries_area_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_local_tries_pkey'))
    )
    op.create_index(op.f('ix_fft_local_tries_workspace_id'), 'fft_local_tries', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_local_tries_area_id'), 'fft_local_tries', ['area_id'], unique=False)
    op.create_table('fft_listeners',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('name', sa.VARCHAR(length=60), autoincrement=False, nullable=False),
    sa.Column('area_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('read_id', sa.INTEGER(), server_default=sa.text('0'), autoincrement=False, nullable=False),
    sa.Column('heard_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['area_id'], ['fft_areas.id'], name=op.f('fft_listeners_area_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_listeners_pkey')),
    sa.UniqueConstraint('workspace_id', 'name', name=op.f('fft_listeners_workspace_id_name_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_table('fft_doc_versions',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('doc', sa.VARCHAR(length=300), autoincrement=False, nullable=False),
    sa.Column('n', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('digest', sa.VARCHAR(length=64), autoincrement=False, nullable=False),
    sa.Column('body', postgresql.BYTEA(), autoincrement=False, nullable=True),
    sa.Column('sent_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_doc_versions_pkey')),
    sa.UniqueConstraint('doc', 'n', name=op.f('fft_doc_versions_doc_n_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_doc_versions_workspace_id'), 'fft_doc_versions', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_doc_versions_doc'), 'fft_doc_versions', ['doc'], unique=False)
    op.create_table('fft_doc_comments',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('doc', sa.VARCHAR(length=300), autoincrement=False, nullable=False),
    sa.Column('page', sa.VARCHAR(length=300), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('n', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('x', sa.DOUBLE_PRECISION(precision=53), autoincrement=False, nullable=False),
    sa.Column('y', sa.DOUBLE_PRECISION(precision=53), autoincrement=False, nullable=False),
    sa.Column('near', sa.VARCHAR(length=200), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('words', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('question_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('sent_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('origin', sa.VARCHAR(length=10), server_default=sa.text("'askdnd'::character varying"), autoincrement=False, nullable=False),
    sa.Column('ext_id', sa.VARCHAR(length=64), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('made_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('doc_version', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['question_id'], ['fft_questions.id'], name=op.f('fft_doc_comments_question_id_fkey'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_doc_comments_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_doc_comments_pkey'))
    )
    op.create_index(op.f('ix_fft_doc_comments_workspace_id'), 'fft_doc_comments', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_doc_comments_doc'), 'fft_doc_comments', ['doc'], unique=False)
    op.create_table('fft_check_waits',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('check_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('pr', sa.VARCHAR(length=300), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['check_id'], ['fft_checks.id'], name=op.f('fft_check_waits_check_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_check_waits_pkey'))
    )
    op.create_index(op.f('ix_fft_check_waits_workspace_id'), 'fft_check_waits', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_check_waits_check_id'), 'fft_check_waits', ['check_id'], unique=False)
    op.create_table('fft_check_versions',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('check_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('version', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('path', sa.VARCHAR(length=500), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('steps', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('expect', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('why', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('before', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('now', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['check_id'], ['fft_checks.id'], name=op.f('fft_check_versions_check_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_check_versions_pkey')),
    sa.UniqueConstraint('check_id', 'version', name=op.f('fft_check_versions_check_id_version_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_fft_check_versions_workspace_id'), 'fft_check_versions', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_check_versions_check_id'), 'fft_check_versions', ['check_id'], unique=False)
    op.create_table('fft_check_issues',
    sa.Column('check_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('issue_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['check_id'], ['fft_checks.id'], name=op.f('fft_check_issues_check_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['issue_id'], ['fft_issues.id'], name=op.f('fft_check_issues_issue_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('check_id', 'issue_id', name=op.f('fft_check_issues_pkey'))
    )
    op.create_table('fft_chats',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('words', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('session', sa.VARCHAR(length=64), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('said_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('filed_as', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('filed_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('filed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_chats_pkey'))
    )
    op.create_index(op.f('ix_fft_chats_workspace_id'), 'fft_chats', ['workspace_id'], unique=False)
    op.create_table('fft_additions',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('item_id', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('workspace_id', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('words', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('where', sa.VARCHAR(length=10), server_default=sa.text("'askdnd'::character varying"), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('answer', sa.VARCHAR(length=10), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('answer_words', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('scope_version', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('on_line', sa.VARCHAR(length=12), server_default=sa.text("''::character varying"), autoincrement=False, nullable=False),
    sa.Column('line_text', sa.TEXT(), server_default=sa.text("''::text"), autoincrement=False, nullable=False),
    sa.Column('on_version', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('held', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('reply_to', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['item_id'], ['fft_items.id'], name=op.f('fft_additions_item_id_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['reply_to'], ['fft_additions.id'], name=op.f('fft_additions_reply_to_fkey'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fft_additions_user_id_fkey'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('fft_additions_pkey'))
    )
    op.create_index(op.f('ix_fft_additions_workspace_id'), 'fft_additions', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_fft_additions_item_id'), 'fft_additions', ['item_id'], unique=False)
    op.create_foreign_key("fft_tries_check_id_fkey", "fft_tries", "fft_checks", ["check_id"], ["id"], ondelete="CASCADE", postgresql_not_valid=True)
    op.create_foreign_key("fft_tries_round_id_fkey", "fft_tries", "fft_rounds", ["round_id"], ["id"], ondelete="SET NULL", postgresql_not_valid=True)
