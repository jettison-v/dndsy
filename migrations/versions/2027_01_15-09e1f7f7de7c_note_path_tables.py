"""The note path's own tables (Roadmap item 64, step 3; Brett's yes, Dec 4): sent_notes, note_issues (Workshop Vibes'
issues as their senders read them, under its numbers), note_issue_parts, sent_note_lines, sent_note_pictures,
note_events and api_keys, each row copied from Found, Fixed, Tried's old tables with its id kept. Only what a note's
sender may read is copied: never an issue's title, nor a line between the team and Claude or one on an issue no note
names (R2). The old tables stay as they are (a later change drops them); while they're read, no older copy of askdnd
can write to them (a share lock, given up after 10 seconds rather than holding up the deploy), and their numbering
moves on by a million, so anything an older copy writes there during the deploy has a number of its own, which the
catch-up copied over (app/fft/catch_up.py, gone with the old tables in b97ac5387765). The new tables number from two million, above every old row and that
range, so a row of theirs never shares a number with one in the old tables (nor sorts below a caught-up line). Undone, what was written in the new tables goes back into the old ones
(a new issue under the first words of a note it was filed from, as askdnd mirrored them before) and they go.

Revision ID: 09e1f7f7de7c
Revises: 1ec9037678e7
Create Date: 2026-12-04 10:29:06.786210

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '09e1f7f7de7c'
down_revision: str | Sequence[str] | None = '1ec9037678e7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("fft_notes", "fft_lines", "fft_pictures", "fft_issues", "fft_ideas", "fft_note_issues", "fft_events", "fft_keys")
NEW_NUMBERED = ("sent_notes", "sent_note_lines", "sent_note_pictures", "note_events", "api_keys")
MOVED = 1_000_000  # (the catch-up's MOVED, app/fft/catch_up.py until b97ac5387765: the old tables' numbering after the move starts at or above it)
NEW_START = 2_000_000  # (the catch-up's NEW_START, until b97ac5387765: the new tables' numbering starts here, above every old row)

COPY = (
    # the issues a note was filed as, or split into (issue 22): where each stands, never its title (R2)
    """INSERT INTO note_issues (id, state, close_reason, close_words, confirm_by, confirm_since)
       SELECT i.id, i.state, i.close_reason, i.close_words, i.confirm_by, i.confirm_since FROM fft_issues i
       WHERE i.id IN (SELECT issue_id FROM fft_notes WHERE issue_id IS NOT NULL UNION SELECT issue_id FROM fft_note_issues)""",
    # every note, with how the idea it joined stands
    """INSERT INTO sent_notes (id, created_at, user_id, first_name, role, kind, text, url, page, context, html, state, filed_as,
                              issue_id, idea_state, idea_reason, seen, told, staging)
       SELECT n.id, n.created_at, n.user_id, n.first_name, n.role, n.kind, n.text, n.url, n.page, n.context, n.html, n.state,
              n.filed_as, n.issue_id, COALESCE(i.state, ''), COALESCE(i.reason, ''), n.seen, n.told, n.staging
       FROM fft_notes n LEFT JOIN fft_ideas i ON i.id = n.idea_id""",
    "INSERT INTO note_issue_parts (note_id, issue_id) SELECT note_id, issue_id FROM fft_note_issues",
    # only the lines a sender may read: their own on their note, and those meant for them, on their note or on an
    # issue a note names (R2: never one between the team and Claude, nor one on an issue no note names)
    """INSERT INTO sent_note_lines (id, created_at, note_id, issue_id, who, "to", text, approved, context)
       SELECT l.id, l.created_at, l.note_id, CASE WHEN l.issue_id IN (SELECT id FROM note_issues) THEN l.issue_id END,
              l.who, l."to", l.text, l.approved, l.context
       FROM fft_lines l
       WHERE (l.note_id IS NOT NULL AND (l.who = 'sender' OR l."to" = 'sender'))
          OR (l.note_id IS NULL AND l."to" = 'sender' AND l.issue_id IN (SELECT id FROM note_issues))""",
    # the pictures of what was copied (a safe copy that was never made stays none)
    """INSERT INTO sent_note_pictures (id, note_id, line_id, kind, key, safe_key)
       SELECT p.id, p.note_id, p.line_id, p.kind, p.key, p.safe_key FROM fft_pictures p
       WHERE (p.note_id IS NOT NULL OR p.line_id IS NOT NULL)
         AND (p.note_id IS NULL OR p.note_id IN (SELECT id FROM sent_notes))
         AND (p.line_id IS NULL OR p.line_id IN (SELECT id FROM sent_note_lines))""",
    """INSERT INTO note_events (id, at, actor, kind, note_id, data)
       SELECT id, at, actor, kind, thing_id, data FROM fft_events WHERE thing = 'note'""",
    """INSERT INTO api_keys (id, name, key_hash, actor, scopes, revoked, created_at)
       SELECT id, name, key_hash, actor, scopes, revoked, created_at FROM fft_keys""",
)

BACK = (
    # an issue mirrored since the move: under the first words of a note filed as it (as askdnd mirrored them before)
    """INSERT INTO fft_issues (id, title, from_player, source, state, close_reason, close_words, confirm_by, confirm_since)
       SELECT i.id, COALESCE(left(n.text, 120), 'An issue'), COALESCE(n.role <> 'admin', true), 'note', i.state, i.close_reason,
              i.close_words, i.confirm_by, i.confirm_since
       FROM note_issues i
       LEFT JOIN LATERAL (SELECT x.text, x.role FROM sent_notes x
                          WHERE x.issue_id = i.id OR x.id IN (SELECT note_id FROM note_issue_parts WHERE issue_id = i.id)
                          ORDER BY x.id LIMIT 1) n ON true
       ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state, close_reason = EXCLUDED.close_reason,
              close_words = EXCLUDED.close_words, confirm_by = EXCLUDED.confirm_by, confirm_since = EXCLUDED.confirm_since""",
    """INSERT INTO fft_notes (id, created_at, user_id, first_name, role, kind, text, url, page, context, html, state, filed_as,
                             issue_id, seen, told, staging)
       SELECT id, created_at, user_id, first_name, role, kind, text, url, page, context, html, state, filed_as, issue_id, seen,
              told, staging FROM sent_notes
       ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state, filed_as = EXCLUDED.filed_as, issue_id = EXCLUDED.issue_id,
              context = EXCLUDED.context, seen = EXCLUDED.seen, told = EXCLUDED.told""",
    """INSERT INTO fft_note_issues (note_id, issue_id) SELECT note_id, issue_id FROM note_issue_parts
       ON CONFLICT DO NOTHING""",
    """INSERT INTO fft_lines (id, created_at, note_id, issue_id, who, user_id, "to", text, approved, context)
       SELECT l.id, l.created_at, l.note_id, l.issue_id, l.who, CASE WHEN l.who = 'sender' THEN n.user_id END, l."to", l.text,
              l.approved, l.context
       FROM sent_note_lines l LEFT JOIN sent_notes n ON n.id = l.note_id
       ON CONFLICT (id) DO UPDATE SET context = EXCLUDED.context""",
    """INSERT INTO fft_pictures (id, note_id, line_id, kind, key, safe_key)
       SELECT id, note_id, line_id, kind, key, safe_key FROM sent_note_pictures
       ON CONFLICT (id) DO NOTHING""",
    """INSERT INTO fft_events (id, at, actor, kind, thing, thing_id, data)
       SELECT id, at, actor, kind, 'note', note_id, data FROM note_events
       ON CONFLICT (id) DO NOTHING""",
    """INSERT INTO fft_keys (id, name, key_hash, actor, scopes, revoked, created_at)
       SELECT id, name, key_hash, actor, scopes, revoked, created_at FROM api_keys
       ON CONFLICT (id) DO UPDATE SET scopes = EXCLUDED.scopes, revoked = EXCLUDED.revoked""",
    """UPDATE fft_ideas i SET state = n.idea_state, reason = n.idea_reason
       FROM fft_notes f JOIN sent_notes n ON n.id = f.id
       WHERE f.idea_id = i.id AND n.idea_state <> ''""",
)


def _next(table: str, after: str) -> str:
    """Its numbering's next value: `after` (an SQL number) plus one."""
    return f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), {after} + 1, false)"


def upgrade() -> None:
    op.create_table('api_keys',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('key_hash', sa.String(length=64), nullable=False),
    sa.Column('actor', sa.String(length=20), nullable=False),
    sa.Column('scopes', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('revoked', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key_hash')
    )
    op.create_table('note_events',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), server_default=sa.text('clock_timestamp()'), nullable=False),
    sa.Column('actor', sa.String(length=40), nullable=False),
    sa.Column('kind', sa.String(length=30), nullable=False),
    sa.Column('note_id', sa.Integer(), nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_note_events_at'), 'note_events', ['at'], unique=False)
    op.create_index(op.f('ix_note_events_kind'), 'note_events', ['kind'], unique=False)
    op.create_index(op.f('ix_note_events_note_id'), 'note_events', ['note_id'], unique=False)
    op.create_table('note_issues',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('state', sa.String(length=10), server_default='to_fix', nullable=False),
    sa.Column('close_reason', sa.String(length=12), server_default='', nullable=False),
    sa.Column('close_words', sa.Text(), server_default='', nullable=False),
    sa.Column('confirm_by', sa.Integer(), nullable=True),
    sa.Column('confirm_since', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['confirm_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('sent_notes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('first_name', sa.String(length=60), server_default='', nullable=False),
    sa.Column('role', sa.String(length=12), server_default='', nullable=False),
    sa.Column('kind', sa.String(length=10), server_default='', nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('url', sa.String(length=1000), server_default='', nullable=False),
    sa.Column('page', sa.String(length=120), server_default='', nullable=False),
    sa.Column('context', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('html', sa.Text(), server_default='', nullable=False),
    sa.Column('state', sa.String(length=10), server_default='waiting', nullable=False),
    sa.Column('filed_as', sa.String(length=10), server_default='', nullable=False),
    sa.Column('issue_id', sa.Integer(), nullable=True),
    sa.Column('idea_state', sa.String(length=12), server_default='', nullable=False),
    sa.Column('idea_reason', sa.Text(), server_default='', nullable=False),
    sa.Column('seen', sa.String(length=40), server_default='', nullable=False),
    sa.Column('told', sa.String(length=40), server_default='', nullable=False),
    sa.Column('staging', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['note_issues.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sent_notes_issue_id'), 'sent_notes', ['issue_id'], unique=False)
    op.create_index(op.f('ix_sent_notes_state'), 'sent_notes', ['state'], unique=False)
    op.create_index(op.f('ix_sent_notes_user_id'), 'sent_notes', ['user_id'], unique=False)
    op.create_table('note_issue_parts',
    sa.Column('note_id', sa.Integer(), nullable=False),
    sa.Column('issue_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['note_issues.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['sent_notes.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('note_id', 'issue_id')
    )
    op.create_index(op.f('ix_note_issue_parts_issue_id'), 'note_issue_parts', ['issue_id'], unique=False)
    op.create_table('sent_note_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('note_id', sa.Integer(), nullable=True),
    sa.Column('issue_id', sa.Integer(), nullable=True),
    sa.Column('who', sa.String(length=10), nullable=False),
    sa.Column('to', sa.String(length=10), server_default='', nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('approved', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('context', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.ForeignKeyConstraint(['issue_id'], ['note_issues.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['sent_notes.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sent_note_lines_issue_id'), 'sent_note_lines', ['issue_id'], unique=False)
    op.create_index(op.f('ix_sent_note_lines_note_id'), 'sent_note_lines', ['note_id'], unique=False)
    op.create_table('sent_note_pictures',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('note_id', sa.Integer(), nullable=True),
    sa.Column('line_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=10), server_default='page', nullable=False),
    sa.Column('key', sa.String(length=200), nullable=False),
    sa.Column('safe_key', sa.String(length=200), nullable=True),
    sa.ForeignKeyConstraint(['key'], ['stored_files.key'], ),
    sa.ForeignKeyConstraint(['line_id'], ['sent_note_lines.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['note_id'], ['sent_notes.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['safe_key'], ['stored_files.key'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sent_note_pictures_line_id'), 'sent_note_pictures', ['line_id'], unique=False)
    op.create_index(op.f('ix_sent_note_pictures_note_id'), 'sent_note_pictures', ['note_id'], unique=False)

    # The copy: an older copy of askdnd still running can't write while it's read (the deploy fails after 10 seconds
    # waiting, rather than holding the old tables up), and anything it writes afterwards is numbered above MOVED
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.execute(f"LOCK TABLE {', '.join(OLD)} IN SHARE MODE")
    for sql in COPY:
        op.execute(sql)
    for table in NEW_NUMBERED:
        op.execute(_next(table, f"GREATEST((SELECT COALESCE(max(id), 0) FROM {table}), {NEW_START - 1})"))  # noqa: S608  (fixed names)
    for table in ("fft_notes", "fft_lines", "fft_pictures", "fft_events", "fft_keys"):
        op.execute(_next(table, f"(SELECT COALESCE(max(id), 0) FROM {table}) + {MOVED - 1}"))  # noqa: S608  (fixed names)


def downgrade() -> None:
    for sql in BACK:
        op.execute(sql)
    for table in ("fft_notes", "fft_lines", "fft_pictures", "fft_events", "fft_keys", "fft_issues"):
        op.execute(_next(table, f"(SELECT COALESCE(max(id), 0) FROM {table})"))  # noqa: S608  (fixed names)
    op.drop_index(op.f('ix_sent_note_pictures_note_id'), table_name='sent_note_pictures')
    op.drop_index(op.f('ix_sent_note_pictures_line_id'), table_name='sent_note_pictures')
    op.drop_table('sent_note_pictures')
    op.drop_index(op.f('ix_sent_note_lines_note_id'), table_name='sent_note_lines')
    op.drop_index(op.f('ix_sent_note_lines_issue_id'), table_name='sent_note_lines')
    op.drop_table('sent_note_lines')
    op.drop_index(op.f('ix_note_issue_parts_issue_id'), table_name='note_issue_parts')
    op.drop_table('note_issue_parts')
    op.drop_index(op.f('ix_sent_notes_user_id'), table_name='sent_notes')
    op.drop_index(op.f('ix_sent_notes_state'), table_name='sent_notes')
    op.drop_index(op.f('ix_sent_notes_issue_id'), table_name='sent_notes')
    op.drop_table('sent_notes')
    op.drop_table('note_issues')
    op.drop_index(op.f('ix_note_events_note_id'), table_name='note_events')
    op.drop_index(op.f('ix_note_events_kind'), table_name='note_events')
    op.drop_index(op.f('ix_note_events_at'), table_name='note_events')
    op.drop_table('note_events')
    op.drop_table('api_keys')
