"""A decision on a Roadmap item (Roadmap item 55, piece 1, Brett's pick: one decision per ask, owned by its item):
a question gets the item it's about, and whether it came from a scope's open questions (its version). Once, the open
questions about an area that belongs to a Roadmap item, and each latest unagreed scope's open questions, become that
item's decisions. Nothing is deleted.

Revision ID: c5d8e1f2a734
Revises: b7e2f4a9c613
Create Date: 2027-01-10
"""

import sqlalchemy as sa
from alembic import op

revision = "c5d8e1f2a734"
down_revision = "b7e2f4a9c613"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fft_questions", sa.Column("item_id", sa.Integer(), sa.ForeignKey("fft_items.id", ondelete="SET NULL"), nullable=True))
    op.add_column("fft_questions", sa.Column("from_scope", sa.Integer(), nullable=True))
    op.create_index("ix_fft_questions_item_id", "fft_questions", ["item_id"])
    bind = op.get_bind()
    # (an open question about an area of a Roadmap build is a decision on its item; the standing Fixes and polish isn't one)
    bind.execute(sa.text("UPDATE fft_questions q SET item_id = a.item_id FROM fft_areas a JOIN fft_items i ON i.id = a.item_id "
                         "WHERE q.about = 'area' AND q.about_id = a.id AND NOT i.standing AND i.section IN ('now', 'next', 'later', 'paused') "
                         "AND q.answered_at IS NULL"))
    # (each item's latest scope, still waiting on Brett: its open questions not answered yet become decisions)
    latest = bind.execute(sa.text(
        "SELECT DISTINCT ON (s.item_id) s.item_id, s.version, s.questions, s.suggested, s.agreed_at, s.changes_at "
        "FROM fft_scopes s JOIN fft_items i ON i.id = s.item_id WHERE NOT i.standing AND i.section IN ('now', 'next', 'later', 'paused') "
        "ORDER BY s.item_id, s.version DESC")).fetchall()
    for item_id, version, questions, suggested, agreed_at, changes_at in latest:
        if agreed_at is not None or changes_at is not None or not questions:
            continue
        answered = {r[0] for r in bind.execute(sa.text(
            "SELECT on_line FROM fft_additions WHERE item_id = :i AND on_version = :v AND on_line LIKE 'q:%'"), {"i": item_id, "v": version})}
        for n, text in enumerate(questions):
            if f"q:{n}" in answered or not (text or "").strip():
                continue
            sug = (suggested or [])[n] if len(suggested or []) > n else ""
            choices = [{"label": sug, "detail": ""}] if sug else []
            bind.execute(sa.text(
                "INSERT INTO fft_questions (about, about_id, item_id, from_scope, text, choices, mine) "
                "VALUES ('item', :i, :i, :v, :t, CAST(:c AS JSONB), :m)"),
                {"i": item_id, "v": version, "t": text, "c": __import__("json").dumps(choices), "m": 0 if sug else None})


def downgrade() -> None:
    op.execute("DELETE FROM fft_questions WHERE about = 'item'")  # (the decisions it made; an upgrade makes them again)
    op.drop_index("ix_fft_questions_item_id", "fft_questions")
    op.drop_column("fft_questions", "from_scope")
    op.drop_column("fft_questions", "item_id")
