"""The roll engine's hand-written data (app/data/rules/<book>.json; the Roll Data Review, Nov 10,
docs/artifacts/roll-data-review.html): one file per book, each entry a spell, feature, feat, item or the like with what
it rolls when used (`rolls`), what it does to another roll (`adds`) and what using an item rolls (`use`). Every entry is
checked here, so a book's worth of entries can't slip in a shape the engine can't play."""

import json
from pathlib import Path

import pytest

from app import roll_recipes as rr
from tests.table_setup import plain_id

BOOKS = sorted((Path(__file__).resolve().parents[1] / "app" / "data" / "rules").glob("*.json"))
KINDS = {"spell", "feature", "feat", "item", "species", "mastery"}
RESOLVE = {"attack", "save", "none"}
EFFECT = {"damage", "heal", "temp", "dice"}
WHEN = {"before", "after_roll", "after_fail", "on_hit", "on_miss", "on_damage", "on_heal", "damage_taken"}
TO = {"attack", "save", "check", "initiative", "damage", "spell damage", "spell healing", "damage_taken"}
WITH = {"weapon", "melee_weapon", "ranged_weapon", "monk_weapon", "finesse", "heavy_weapon", "unarmed", "spell", "this_item"}  # (roll_plan.traits)


def entries():
    for f in BOOKS:
        data = json.loads(f.read_text())
        assert data["book"] == f.stem and data["about"]
        for e in data["entries"]:
            yield f.stem, e


def test_there_is_a_file_per_book():
    assert {f.stem for f in BOOKS} >= {"srd-5.2.1", "phb-2024", "dmg-2024", "other-books"}


@pytest.mark.parametrize("book, e", list(entries()), ids=plain_id)
def test_every_entry_has_a_shape_the_engine_plays(book, e):
    assert e["kind"] in KINDS and e["name"].strip() == e["name"] and e["name"]
    assert book != "other-books" or e.get("book"), "an entry from another book names its book"
    assert {"rolls", "adds", "use", "after_hit", "why"} & set(e), "an entry says what it does"
    for r in e.get("rolls") or []:
        assert r["resolve"] in RESOLVE and r["effect"] in EFFECT and r["name"]
        assert r["dice"] and all(rr.parse_part(p.replace("{", "").replace("}", "").replace("level:", "").replace("mod:", "")) or "{" in p for p in r["dice"])
        assert r.get("when") in (None, "on_hit")
        if r["resolve"] == "save":
            assert r.get("save") and r.get("success") in ("half", "none")
    for a in e.get("adds") or []:
        assert a["name"] and a["when"] in WHEN and set(a.get("to") or []) <= TO
        assert a.get("amount") or a.get("reduces") or a.get("op") in ("words", "save", "type", "twice", "max"), "an add says what it does"
        assert a.get("op", "add") in ("add", "words", "save", "type", "twice", "max", "self_heal")
        if a.get("op") in ("max", "self_heal"):  # (what a spell's healing does instead of a number added: the roll card plays it)
            assert a["to"] == ["spell healing"] and a["when"] == "on_heal" and (a["op"] == "max" or a.get("amount"))
        assert set(a.get("with") or []) <= WITH, a.get("with")
    if row := e.get("row"):  # (a feature that rolls but isn't one of D&D Beyond's actions: its own Battle row)
        assert e.get("rolls") and row.get("cost") in ("Action", "Bonus action", "Reaction", "No action") and row.get("when")
    assert e.get("remind") in (None, "zero", "rest", "turn"), "where it's recalled: at 0 Hit Points, after a rest, at your turn"


def test_names_are_unique_within_a_kind():
    seen = {}
    for book, e in entries():
        key = (e["kind"], e["name"].replace("’", "'"), e.get("class"), e.get("sub"))  # (Guided Strike: a War Domain's and a Conquest Paladin's)
        assert key not in seen, f"{key} is in {seen[key]} and {book}"
        seen[key] = book


def test_the_compiled_recipes_are_the_book_files():
    """The outside review's R5 (Nov 10): app/data/roll_recipes.json is compiled from the book files by
    scripts/roll_audit.py; an edit to a book that wasn't compiled fails here, not at the table."""
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import roll_audit

    stored = json.loads((root / "app" / "data" / "roll_recipes.json").read_text())
    assert stored == json.loads(json.dumps(roll_audit.compiled(), sort_keys=True)), "run: uv run python scripts/roll_audit.py"


@pytest.mark.parametrize("name", ["big_c", "cole", "no_name", "trah"])
def test_what_a_sheet_adds_is_worked_out_again_whenever_it_could_change(name):
    """The outside review's R8 (Nov 10): `rules_book.adds` keeps its answer for what the sheet says; each thing it reads,
    changed in place, gives the answer worked out fresh, never the kept one."""
    import copy

    from app import rules_book
    from tests.test_roll_plan import sheet as party_sheet

    s = party_sheet(name)

    def check():
        assert rules_book.adds(s) == rules_book._adds(copy.deepcopy(s))

    check()
    s["classes"][0]["level"] += 4
    check()
    s["classes"][0]["subclass"] = "Something Else"
    check()
    s["proficiency_bonus"] = (s.get("proficiency_bonus") or 2) + 1
    check()
    s["abilities"][0]["modifier"] = (s["abilities"][0].get("modifier") or 0) + 3
    check()
    cha = next(a for a in s["abilities"] if a.get("short") == "Cha")
    cha["modifier"] = 4
    check()
    cha["key"] = "nothing"  # (an ability is found by its key or its short name: each alone changes the answer)
    check()
    cha["short"] = "Non"
    check()
    s["features"].append({"name": "Great Weapon Master", "source": "Feat"})
    check()
    s["actions"].append({"name": "Stunning Strike"})
    check()
    s["spells"].append({"name": "Hunter's Mark"})
    check()
    s["inventory"].append({"name": "Flame Tongue Longsword", "base_name": "Longsword", "key": "item:1", "equipped": True,
                           "category": "Weapon"})
    check()
    s["inventory"][-1]["equipped"] = False
    check()
    s["inventory"][-1]["category"] = "Other Gear"  # (carried, not a weapon: it counts unequipped)
    check()
    s["inventory"][-1]["category"] = "Weapon"
    s["inventory"][-1] |= {"equipped": True, "attunement": "required"}
    check()
    s["_item_choices"] = {"1": "Chromatic"}
    check()
    # and each changed in place, as a feat retrained or an item swapped is (the same count of everything: Nov 15,
    # mutation testing found the key could lose a field the appends above never noticed)
    s["features"][-1]["name"] = "Charger"
    check()
    s["features"][-1]["source"] = "Species"
    check()
    s["actions"][-1]["name"] = "Healing Hands"
    check()
    s["spells"][-1]["name"] = "Branding Smite"
    check()
    s["inventory"][-1] |= {"attunement": "", "name": "Frost Brand Longsword"}
    check()
    s["inventory"][-1] |= {"name": "Grandfather's Sword", "base_name": "Flame Tongue"}
    check()
    s["inventory"][-1] |= {"name": "Vicious Longsword", "base_name": "Vicious Longsword"}
    check()
    s["inventory"][-1]["own_rules"] = True  # (the 2014 copy of it isn't the 2024 rule's)
    check()
    s["inventory"].append({"name": "Dragon-Touched Focus", "key": "item:5", "equipped": True, "category": "Wondrous item"})
    s["_item_choices"] = {"5": "Chromatic"}
    check()
    s["inventory"][-1]["key"] = "item:6"
    check()
    s["classes"][0]["name"] = "Wizard"
    check()
