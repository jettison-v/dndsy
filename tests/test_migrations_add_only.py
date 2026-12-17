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
# Asking more of rows the older code writes (the independent review of #637): a column made NOT NULL, or a new unique,
# check or foreign key constraint. Each says on its line why the older code's rows still pass (`# tightens: <why>`)
TIGHTENS = ("op.create_unique_constraint", "op.create_check_constraint", "op.create_foreign_key")
KNOWN_TIGHTENING = {"2027_01_05-d1f6a2c4e857_book_covers.py"}  # (unique on the column it adds, which older code never writes)


def _upgrade(text: str) -> str:
    start = text.find("def upgrade(")
    end = text.find("def downgrade(", start)
    return text[start:end] if start >= 0 else ""


def _new(f: Path) -> bool:
    return f.name[: len(SINCE)] >= SINCE


def test_a_standing_rule_new_migrations_only_add():
    bad = []
    for f in sorted(VERSIONS.glob("*.py")):
        if not _new(f):
            continue
        for line in _upgrade(f.read_text()).splitlines():
            if TAKES_AWAY.search(line) and "# removal:" not in line:
                bad.append(f"{f.name}: {line.strip()}")
    assert not bad, "A migration takes something away in the same change (removals come later, marked # removal:):\n" + "\n".join(bad)


def _calls(text: str, name: str) -> list[str]:
    """Each `name(...)` call in `text`, whole (its parentheses balanced, over several lines too), with the rest of the
    line it ends on (its comment)."""
    out, at = [], text.find(name + "(")
    while at >= 0:
        depth, i = 0, at + len(name)
        for i in range(at + len(name), len(text)):
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            if depth == 0:
                break
        line_end = text.find("\n", i)
        out.append(text[at:line_end if line_end >= 0 else len(text)])
        at = text.find(name + "(", i)
    return out


def _code(call: str) -> str:
    """A call without its comment or spaces."""
    return re.sub(r"\s+", "", call.split("#")[0])


def _needs_a_default(call: str) -> bool:
    code = _code(call)
    return "nullable=False" in code and ("server_default" not in code or "server_default=None" in code)


def _tightening(upgrade: str) -> list[str]:
    calls = [c for name in TIGHTENS for c in _calls(upgrade, name)]
    calls += [c for c in _calls(upgrade, "op.alter_column") if "nullable=False" in _code(c)]
    return [c for c in calls if "# tightens:" not in c]


def test_a_standing_rule_a_column_added_has_a_default_the_older_code_needn_t_fill():
    """Issue 351: a way back (docs/undo.md) runs the code before a deploy on the database after it (scripts/migrate.py),
    so a column a new migration adds to a table that was there before is one the older code doesn't know: it must be
    nullable or have a server default (not None), or every row that code adds fails."""
    bad = [f"{f.name}: {' '.join(call.split())[:160]}" for f in sorted(VERSIONS.glob("*.py")) if _new(f)
           for call in _calls(_upgrade(f.read_text()), "op.add_column") if _needs_a_default(call)]
    assert not bad, "A column added without a default the older code could leave out:\n" + "\n".join(bad)


def test_a_standing_rule_nothing_asks_more_of_rows_the_older_code_writes_unsaid():
    """Issue 351 (the independent review of #637): on a way back the older code writes rows into the newer database, so
    a migration that asks more of them (a column made NOT NULL, a new unique, check or foreign key constraint) says on
    its line why the older code's rows still pass (`# tightens: <why>`), or it's refused."""
    bad = [f"{f.name}: {' '.join(call.split())[:160]}" for f in sorted(VERSIONS.glob("*.py"))
           if _new(f) and f.name not in KNOWN_TIGHTENING for call in _tightening(_upgrade(f.read_text()))]
    assert not bad, "A migration asks more of rows the older code writes, without saying why they still pass:\n" + "\n".join(bad)


def test_the_default_rule_catches_one_without():
    assert _needs_a_default('op.add_column("x", sa.Column("a", sa.String(10),\n    nullable=False))')
    assert _needs_a_default('op.add_column("x", sa.Column("a", sa.String(10), nullable=False, server_default=None))')
    assert not _needs_a_default('op.add_column("x", sa.Column("a", sa.String(10), nullable=False, server_default=""))')
    assert not _needs_a_default('op.add_column("x", sa.Column("a", sa.Integer(), nullable=True))')
    assert _calls('op.add_column("x", sa.Column("a", sa.String(10)))  # why\nop.add_column("y", z)', "op.add_column") == [
        'op.add_column("x", sa.Column("a", sa.String(10)))  # why', 'op.add_column("y", z)']


def test_the_tightening_rule_catches_each_kind():
    for line in ('op.alter_column("x", "a", nullable=False)', 'op.alter_column("x", "a",\n    existing_type=sa.Text(), nullable=False)',
                 'op.create_unique_constraint("uq", "x", ["a"])', 'op.create_check_constraint("ck", "x", "a > 0")',
                 'op.create_foreign_key("fk", "x", "y", ["a"], ["id"])'):
        assert _tightening(line), line
        assert not _tightening(line + "  # tightens: on the column it adds, which older code never writes")
    assert not _tightening('op.alter_column("x", "a", nullable=True)')


def test_the_rule_catches_a_removal():
    assert TAKES_AWAY.search('op.drop_column("fft_areas", "lane")')
    assert TAKES_AWAY.search('op.alter_column("fft_areas", "lane", type_=sa.String(20))')
    assert TAKES_AWAY.search('op.alter_column("x", "a", new_column_name="b")')
    assert not TAKES_AWAY.search('op.add_column("fft_areas", sa.Column("lane", sa.String(10)))')
    assert not TAKES_AWAY.search('op.alter_column("x", "a", server_default="")')
