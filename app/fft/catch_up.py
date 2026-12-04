"""What an older copy of askdnd still wrote into the old tables while a deploy changed over (Roadmap item 64, step 3):
the move to the note path's own tables (migration 2027_01_15) copied every row and moved the old tables' numbering on
by `MOVED`, so anything written there afterwards has a number of its own above it. Every 5 minutes, until step 3's
second pull request drops the old tables (and this file), those rows are copied over with their ids, as the migration
did: never a line between the team and Claude, nor one on an issue no note names (R2). A row already here is left as
it is. What the older copy changed on a note that was already copied comes back with Workshop Vibes' replies, asked
from the start again in the first half hour of each new version (app/fft/wv.py `tick`)."""

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MOVED = 1_000_000  # (the old tables' numbering after the move starts at or above this; every older row is below it)

STEPS = (
    ("note_issues", """
        INSERT INTO note_issues (id, state, close_reason, close_words, confirm_by, confirm_since)
        SELECT i.id, i.state, i.close_reason, i.close_words, i.confirm_by, i.confirm_since FROM fft_issues i
        WHERE i.id IN (SELECT issue_id FROM fft_notes WHERE id >= :moved AND issue_id IS NOT NULL)
        ON CONFLICT (id) DO NOTHING"""),
    ("sent_notes", """
        INSERT INTO sent_notes (id, created_at, user_id, first_name, role, kind, text, url, page, context, html, state, filed_as,
                                issue_id, idea_state, idea_reason, seen, told, staging)
        SELECT n.id, n.created_at, n.user_id, n.first_name, n.role, n.kind, n.text, n.url, n.page, n.context, n.html, n.state,
               n.filed_as, n.issue_id, COALESCE(i.state, ''), COALESCE(i.reason, ''), n.seen, n.told, n.staging
        FROM fft_notes n LEFT JOIN fft_ideas i ON i.id = n.idea_id
        WHERE n.id >= :moved
        ON CONFLICT (id) DO NOTHING"""),
    ("sent_note_lines", """
        INSERT INTO sent_note_lines (id, created_at, note_id, issue_id, who, "to", text, approved, context)
        SELECT l.id, l.created_at, l.note_id, CASE WHEN l.issue_id IN (SELECT id FROM note_issues) THEN l.issue_id END,
               l.who, l."to", l.text, l.approved, l.context
        FROM fft_lines l
        WHERE l.id >= :moved
          AND ((l.note_id IN (SELECT id FROM sent_notes) AND (l.who = 'sender' OR l."to" = 'sender'))
               OR (l.note_id IS NULL AND l."to" = 'sender' AND l.issue_id IN (SELECT id FROM note_issues)))
        ON CONFLICT (id) DO NOTHING"""),
    ("sent_note_pictures", """
        INSERT INTO sent_note_pictures (id, note_id, line_id, kind, key, safe_key)
        SELECT p.id, p.note_id, p.line_id, p.kind, p.key, p.safe_key FROM fft_pictures p
        WHERE p.id >= :moved AND (p.note_id IS NOT NULL OR p.line_id IS NOT NULL)
          AND (p.note_id IS NULL OR p.note_id IN (SELECT id FROM sent_notes))
          AND (p.line_id IS NULL OR p.line_id IN (SELECT id FROM sent_note_lines))
        ON CONFLICT (id) DO NOTHING"""),
    ("note_events", """
        INSERT INTO note_events (id, at, actor, kind, note_id, data)
        SELECT e.id, e.at, e.actor, e.kind, e.thing_id, e.data FROM fft_events e
        WHERE e.id >= :moved AND e.thing = 'note'
        ON CONFLICT (id) DO NOTHING"""),
)


def catch_up(db: Session) -> dict[str, int]:
    """Copy what was written into the old tables since the move: rows per new table (none once they're gone)."""
    if not inspect(db.connection()).has_table("fft_notes"):
        return {}
    got = {table: db.execute(text(sql), {"moved": MOVED}).rowcount for table, sql in STEPS}
    db.commit()
    return got
