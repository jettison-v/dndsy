"""What an older copy of askdnd still wrote into the old tables while a deploy changed over (Roadmap item 64, step 3):
the move to the note path's own tables (migration 2027_01_15) copied every row and moved the old tables' numbering on
by `MOVED`, so anything written there afterwards has a number of its own above it (and the new tables' own numbering
starts above that range, at `NEW_START`, so the two never meet). Every 5 minutes, until step 3's second pull request
drops the old tables (and this file), those rows are copied over with their ids, as the migration did: never a line
between the team and Claude, nor one on an issue no note names (R2), nor a reply the new tables already brought back
from Workshop Vibes under the same name. A row already here is left as it is. What the older copy changed on a note
that was already copied comes back with Workshop Vibes' replies, asked from the start again once, in the first half
hour after the move (app/fft/wv.py `tick`)."""

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MOVED = 1_000_000  # (the old tables' numbering after the move starts at or above this; every older row is below it)
NEW_START = 2_000_000  # (the new tables' numbering starts here: above every old row and the older copy's range)

STEPS = (
    # the issues the older copy's notes were filed as, or split into
    ("note_issues", """
        INSERT INTO note_issues (id, state, close_reason, close_words, confirm_by, confirm_since)
        SELECT i.id, i.state, i.close_reason, i.close_words, i.confirm_by, i.confirm_since FROM fft_issues i
        WHERE i.id IN (SELECT issue_id FROM fft_notes WHERE id >= :moved AND issue_id IS NOT NULL
                       UNION SELECT issue_id FROM fft_note_issues WHERE note_id >= :moved)
        ON CONFLICT (id) DO NOTHING"""),
    ("sent_notes", """
        INSERT INTO sent_notes (id, created_at, user_id, first_name, role, kind, text, url, page, context, html, state, filed_as,
                                issue_id, idea_state, idea_reason, seen, told, staging)
        SELECT n.id, n.created_at, n.user_id, n.first_name, n.role, n.kind, n.text, n.url, n.page, n.context, n.html, n.state,
               n.filed_as, n.issue_id, COALESCE(i.state, ''), COALESCE(i.reason, ''), n.seen, n.told, n.staging
        FROM fft_notes n LEFT JOIN fft_ideas i ON i.id = n.idea_id
        WHERE n.id >= :moved
        ON CONFLICT (id) DO NOTHING"""),
    ("note_issue_parts", """
        INSERT INTO note_issue_parts (note_id, issue_id)
        SELECT note_id, issue_id FROM fft_note_issues
        WHERE note_id >= :moved AND note_id IN (SELECT id FROM sent_notes) AND issue_id IN (SELECT id FROM note_issues)
        ON CONFLICT DO NOTHING"""),
    ("sent_note_lines", """
        INSERT INTO sent_note_lines (id, created_at, note_id, issue_id, who, "to", text, approved, context)
        SELECT l.id, l.created_at, l.note_id, CASE WHEN l.issue_id IN (SELECT id FROM note_issues) THEN l.issue_id END,
               l.who, l."to", l.text, l.approved, l.context
        FROM fft_lines l
        WHERE l.id >= :moved
          AND ((l.note_id IN (SELECT id FROM sent_notes) AND (l.who = 'sender' OR l."to" = 'sender'))
               OR (l.note_id IS NULL AND l."to" = 'sender' AND l.issue_id IN (SELECT id FROM note_issues)))
          AND NOT (l.context ? 'wv_key' AND EXISTS (SELECT 1 FROM sent_note_lines s WHERE s.context->>'wv_key' = l.context->>'wv_key'))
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
    # a key made by the older copy (none already here under its number or its hash: ON CONFLICT covers both)
    ("api_keys", """
        INSERT INTO api_keys (id, name, key_hash, actor, scopes, revoked, created_at)
        SELECT id, name, key_hash, actor, scopes, revoked, created_at FROM fft_keys
        WHERE id >= :moved
        ON CONFLICT DO NOTHING"""),
)


def catch_up(db: Session) -> dict[str, int]:
    """Copy what was written into the old tables since the move: rows per new table (none once they're gone)."""
    if not inspect(db.connection()).has_table("fft_notes"):
        return {}
    got = {table: db.execute(text(sql), {"moved": MOVED}).rowcount for table, sql in STEPS}
    db.commit()
    return got
