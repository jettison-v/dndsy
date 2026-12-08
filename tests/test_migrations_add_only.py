"""A standing rule (Brett's picks, Nov 19, Work Flow, Sized to Grow › At every level: "Database changes only add;
removals come later"): a new migration's upgrade() only adds. Then the code before it still runs on the database after
it, so undoing a bad deploy is safe (docs/undo.md). Taking something away (a column, a table, a rename, a type) comes in
a later change, once no released code uses it, and says so on the line: `# removal: <the revision that stopped using it>`.
Migrations before this rule (dated before 2026_12_08) are as they were."""

import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parent.parent / "migrations" / "versions"
SINCE = "2026_12_08"
TAKES_AWAY = re.compile(r"op\.(drop_column|drop_table|rename_table)\(|op\.alter_column\([^)]*(new_column_name|type_)\s*=")


def _upgrade(text: str) -> str:
    start = text.find("def upgrade(")
    end = text.find("def downgrade(", start)
    return text[start:end] if start >= 0 else ""


def test_a_standing_rule_new_migrations_only_add():
    bad = []
    for f in sorted(VERSIONS.glob("*.py")):
        if f.name[: len(SINCE)] < SINCE:
            continue
        for line in _upgrade(f.read_text()).splitlines():
            if TAKES_AWAY.search(line) and "# removal:" not in line:
                bad.append(f"{f.name}: {line.strip()}")
    assert not bad, "A migration takes something away in the same change (removals come later, marked # removal:):\n" + "\n".join(bad)


def _calls(text: str, name: str) -> list[str]:
    """Each `name(...)` call in `text`, whole (its parentheses balanced, over several lines too)."""
    out, at = [], text.find(name + "(")
    while at >= 0:
        depth, i = 0, at + len(name)
        for i in range(at + len(name), len(text)):
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            if depth == 0:
                break
        out.append(text[at:i + 1])
        at = text.find(name + "(", i)
    return out


def _needs_a_default(call: str) -> bool:
    return "nullable=False" in call.replace(" ", "") and "server_default" not in call


def test_a_standing_rule_a_column_added_has_a_default_the_older_code_needn_t_fill():
    """Issue 351: a way back (docs/undo.md) runs the code before a deploy on the database after it (scripts/migrate.py),
    so a column a new migration adds to a table that was there before is one the older code doesn't know: it must be
    nullable or have a server default, or every row that code adds fails."""
    bad = [f"{f.name}: {' '.join(call.split())[:160]}" for f in sorted(VERSIONS.glob("*.py")) if f.name[: len(SINCE)] >= SINCE
           for call in _calls(_upgrade(f.read_text()), "op.add_column") if _needs_a_default(call)]
    assert not bad, "A column added without a default the older code could leave out:\n" + "\n".join(bad)


def test_the_default_rule_catches_one_without():
    assert _needs_a_default('op.add_column("x", sa.Column("a", sa.String(10),\n    nullable=False))')
    assert not _needs_a_default('op.add_column("x", sa.Column("a", sa.String(10), nullable=False, server_default=""))')
    assert not _needs_a_default('op.add_column("x", sa.Column("a", sa.Integer(), nullable=True))')
    assert _calls('op.add_column("x", sa.Column("a", sa.String(10)))\nop.add_column("y", z)', "op.add_column") == [
        'op.add_column("x", sa.Column("a", sa.String(10)))', 'op.add_column("y", z)']


def test_the_rule_catches_a_removal():
    assert TAKES_AWAY.search('op.drop_column("fft_areas", "lane")')
    assert TAKES_AWAY.search('op.alter_column("fft_areas", "lane", type_=sa.String(20))')
    assert TAKES_AWAY.search('op.alter_column("x", "a", new_column_name="b")')
    assert not TAKES_AWAY.search('op.add_column("fft_areas", sa.Column("lane", sa.String(10)))')
    assert not TAKES_AWAY.search('op.alter_column("x", "a", server_default="")')
