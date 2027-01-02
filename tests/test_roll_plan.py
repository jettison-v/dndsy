"""The roll plan (app/roll_plan.py; Brett chose the Roll Card Prototype, Nov 9, and asked how every rolling action gets the
right metadata): each Battle option on the party's saved sheets has a plan the roll card can play, every gap is known
with what fills it, and docs/rules/roll-coverage.md says where each stands."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import ddb, roll_plan, spellbook
from app.character_views import options

ROOT = Path(__file__).resolve().parents[1]
PARTY = ["big_c", "cole", "no_name", "trah"]


def sheet(name: str) -> dict:
    return ddb.parse_character(ddb.sanitize(json.loads((ROOT / "tests" / "fixtures" / "ddb" / f"{name}.json").read_text())["data"]))


@pytest.fixture(scope="module")
def plans() -> dict[str, list[dict]]:
    return {n: roll_plan.plans(sheet(n)) for n in PARTY}


def by(plans, who, name):
    return next(p for p in plans[who] if p["name"] == name)


def test_every_plan_is_one_the_card_can_play(plans):
    for who, ps in plans.items():
        for p in ps:
            assert p["status"] in ("ready", "unchecked", "gap", "no roll"), (who, p["name"])
            assert set(p["steps"]) <= {"choose", "attack", "save", "damage", "heal", "apply", "modify"}, (who, p["name"])
            assert ("attack" in p["steps"]) == bool(p["attack"]) and ("save" in p["steps"]) == bool(p["save"]), (who, p["name"])
            if p["attack"]:
                assert isinstance(p["attack"]["bonus"], int), (who, p["name"])
            if p["save"]:
                assert re.fullmatch(r"Str|Dex|Con|Int|Wis|Cha", p["save"]["ability"]) and p["save"]["dc"], (who, p["name"])
            for part in p["damage"] + p["heal"]:
                assert part["dice"] or isinstance(part["flat"], int), (who, p["name"], part)  # (Trah's Unarmed Strike: 1 + Str −1 = 0)
                assert not part["dice"] or re.fullmatch(r"\d+d\d+", part["dice"]), (who, p["name"], part)
            if p["damage"] or p["heal"]:
                assert p["steps"][-1] == "apply", (who, p["name"])
            assert set(p["sources"].values()) <= {"correction", "checked", "sheet", "rule", "ddb", "text"}, (who, p["name"])


def test_every_gap_is_known_with_what_fills_it(plans):
    """A new rolling action with dice the plan doesn't roll fails here: give it a plan, or say what fills it in
    roll_plan.KNOWN_GAPS. One that's filled comes off the list."""
    gaps = {p["name"] for ps in plans.values() for p in ps if p["status"] == "gap"}
    assert gaps - set(roll_plan.KNOWN_GAPS) == set(), "Gaps with no reason: give them a plan or a KNOWN_GAPS line"
    assert set(roll_plan.KNOWN_GAPS) - gaps == set(), "Filled: take them off KNOWN_GAPS"
    assert gaps == set() and not [p for ps in plans.values() for p in ps if p["status"] == "unchecked"]  # (Nov 9: every party roll checked)


def test_the_unarmed_strike_asks_first(plans):
    p = by(plans, "no_name", "Unarmed Strike")
    assert p["steps"] == ["choose", "attack", "damage", "apply"]
    assert [o["name"] for o in p["choice"]["options"]] == ["Damage", "Grapple", "Shove"] and "(DC 15)" in p["choice"]["options"][1]["says"]
    assert p["attack"] == {"bonus": 7} and (p["damage"][0]["dice"], p["damage"][0]["flat"], p["damage"][0]["type"]) == ("1d8", 4, "bludgeoning")
    assert "Stunning Strike" in [r["name"] for r in p["riders"]]


def test_a_mastered_weapon_says_its_mastery(plans):
    """Feedback (Nov 9): the roll card left out what the roll window's row says, a weapon's mastery (Trah's Shortsword:
    Vex). It's a rider in words, on a hit; Graze's is on a miss."""
    vex = [r for r in by(plans, "trah", "Shortsword")["riders"] if r["on"] == "mastery"]
    assert vex == [{"name": "Vex", "when": "hit", "says": roll_plan.class_rules.MASTERIES["Vex"], "on": "mastery"}]
    graze = roll_plan.plan({}, {"name": "Greatsword", "hit": "+5", "kind": "attack", "dice": "2d6", "tags": ["Mastery: Graze"]})
    assert [(r["name"], r["when"]) for r in graze["riders"]] == [("Graze", "miss")]
    assert not roll_plan.plan({}, {"name": "Club", "hit": "+5", "kind": "attack", "dice": "1d4", "tags": ["Mastery: Nonsense"]})["riders"]


def test_a_checked_recipe_decides_attack_or_save():
    """Inflict Wounds: D&D Beyond's sheet has the 2014 attack roll, the 2024 rules a Constitution save."""
    p = next(p for p in roll_plan.plans(sheet("big_c")) if p["name"] == "Inflict Wounds")
    assert p["attack"] is None and p["save"]["ability"] == "Con" and p["save"]["dc"] == 14 and p["status"] == "ready"
    assert "the 2024 rules make it a save" in p["notes"][0]


def test_an_upcast_spell_has_its_levels_and_their_dice(plans):
    """Cure Wounds at each slot Big C has: the levels are the card's Cast at, not a step of their own (the roll audit,
    Nov 10: Spiritual Weapon's "At what level?" was played as Grapple's choice), and its dice at each level are worked
    out on the server (`effects`), the same as the browser worked them out before (every recipe, every level)."""
    p = by(plans, "big_c", "Cure Wounds")
    assert "choose" not in p["steps"] and p["choice"] is None and p["levels"] == [1, 2, 3] and p["heal"][0]["dice"] == "2d8"
    e = roll_plan.effects(roll_plan.rr.spell("Cure Wounds"), sheet("big_c"), "Cure Wounds", False)
    assert [e["effects"][0]["at"][str(x)]["parts"][0] for x in (1, 2, 3)] == ["2d8", "4d8", "6d8"]
    assert e["effects"][0]["at"]["1"]["parts"][-1] == "+3 spellcasting modifier"


def test_a_cantrip_grows_with_the_character_and_true_strike_waits_for_5():
    rec = {"level": 0, "events": [{"on": "hit", "parts": ["1d10 fire"], "cantrip": "dice"}, {"on": "hit", "parts": ["1d6 radiant"], "cantrip": "extra"}]}
    assert [roll_plan.at_level(rec, rec["events"][0], 0, lv)["parts"] for lv in (1, 5, 11, 17)] == [["1d10 fire"], ["2d10 fire"], ["3d10 fire"], ["4d10 fire"]]
    assert roll_plan.at_level(rec, rec["events"][1], 0, 4) is None and roll_plan.at_level(rec, rec["events"][1], 0, 11)["parts"] == ["2d6 radiant"]


def test_every_roll_button_kind_gets_a_plan_the_card_can_play():
    """Each kind of roll button (app/roll_plan.py `button`): what the card plays, decided here, never in the browser."""
    b = roll_plan.button
    assert b("check", "Stealth check", "+6")["adv_keys"] == ["check", "check:dex", "d20"] and b("check", "Stealth check", "+6")["bonus"] == 6
    assert b("check", "Initiative", "+3")["adv_keys"][0] == "initiative" and "Surprised" in b("check", "Initiative", "+3")["notes"][0]
    assert b("save", "Con save", "+2")["play"] == "d20" and "Concentration" in b("save", "Con save", "+2")["notes"][0]
    assert b("death", "Death save")["play"] == "death" and b("heal", "Hit Point Die", "", "1d8+1")["play"] == "single"
    assert b("damage", "Fireball", save="Dex 15")["save"] == {"ability": "Dex", "dc": 15, "success": ""}
    assert b("attack", "Unarmed Strike", "+5", "1")["flat"] == 1 and b("dice", "Dice")["play"] == "single"


def test_the_coverage_report_is_current():
    """docs/rules/roll-coverage.md is what scripts/roll_coverage.py writes for the party's sheets."""
    before = (ROOT / "docs" / "rules" / "roll-coverage.md").read_text()
    subprocess.run([sys.executable, str(ROOT / "scripts" / "roll_coverage.py")], check=True, capture_output=True, cwd=ROOT)
    assert (ROOT / "docs" / "rules" / "roll-coverage.md").read_text() == before, "Run scripts/roll_coverage.py"


def test_spells_from_other_books_roll_as_their_own_words_say(plans):
    """The table's sheets have spells from older books (Xanathar's, Tasha's, the 2014 PHB): checked recipes, by hand."""
    smite = by(plans, "big_c", "Branding Smite")
    assert smite["riders"] and smite["riders"][0]["parts"][0]["dice"] == "2d6" and "damage" not in smite["steps"]  # (on the next hit, not on casting)
    depth = by(plans, "cole", "Depth Charge")
    assert depth["save"]["ability"] == "Con" and depth["damage"][0]["dice"] == "7d6" and depth["alternatives"][0]["parts"][0]["dice"] == "9d6"
    lance = by(plans, "trah", "Raulothim's Psychic Lance")
    assert lance["save"] == {"ability": "Int", "dc": 15, "success": "half"} and lance["status"] == "ready"


def test_features_roll_their_own_shape_with_the_sheets_numbers(plans):
    um = by(plans, "no_name", "Uncanny Metabolism")
    assert um["steps"] == ["heal", "apply"] and (um["heal"][0]["dice"], um["heal"][0]["flat"]) == ("1d8", 6)  # Martial Arts die + Monk 6
    redirect = by(plans, "no_name", "Deflect Attack: Redirect Attack")
    assert redirect["save"]["ability"] == "Dex" and redirect["save"]["dc"] == 14 and (redirect["damage"][0]["dice"], redirect["damage"][0]["flat"]) == ("2d8", 4)
    assert roll_plan.fill("{sneak}d6", {"classes": [{"name": "Rogue", "level": 5}]}) == "3d6"
    assert roll_plan.fill("{lands_aid}d6 necrotic", {"classes": [{"name": "Druid", "level": 10}]}) == "3d6 necrotic"


def test_what_changes_another_roll_is_a_modifier(plans):
    """Guidance, Favored by the Gods, Deflect Attacks: the card's pills (Brett's prototype), never a roll of their own."""
    g = by(plans, "cole", "Guidance")
    assert g["steps"] == ["modify"] and g["modifier"]["when"] == "before" and g["modifier"]["to"] == ["check"] and g["modifier"]["adds"] == "1d4"
    favored = by(plans, "big_c", "Favored by the Gods")
    assert favored["modifier"]["when"] == "after_fail" and favored["modifier"]["adds"] == "2d4"
    assert "Favored by the Gods" in [m["name"] for m in by(plans, "big_c", "Hammer of Thunderbolts (Maul)")["modifiers"]]
    deflect = by(plans, "no_name", "Deflect Attack")
    assert deflect["modifier"]["when"] == "damage_taken" and deflect["modifier"]["reduces"].startswith("1d10")


def test_riders_are_only_the_ones_that_can_apply(plans):
    from app.character_views import options

    """The roll audit (Nov 10): Eldritch Blast's card listed Savage Attacker, Stunning Strike and Empowered Strikes
    (a weapon's or an Unarmed Strike's), and the Maul's listed Guided Strike and Favored by the Gods under On a hit.
    Each rider applies where its own words say, at the time they say; one that's already a pill isn't said again."""
    blast = {r["name"] for r in by(plans, "no_name", "Eldritch Blast")["riders"]}
    assert not blast & {"Savage Attacker", "Stunning Strike", "Empowered Strikes"}
    strike = {r["name"] for r in by(plans, "no_name", "Unarmed Strike")["riders"]}
    assert {"Stunning Strike", "Empowered Strikes"} <= strike
    assert "Stunning Strike" not in {r["name"] for r in by(plans, "no_name", "Dart")["riders"]}  # (not a Monk weapon)
    assert "Stunning Strike" in {r["name"] for r in by(plans, "no_name", "Vicious Quarterstaff")["riders"]}
    maul = next(p for p in plans["big_c"] if p["name"].startswith("Hammer of Thunderbolts"))
    when = {r["name"]: r["when"] for r in maul["riders"]}
    assert when.get("Savage Attacker") == "hit" and "Favored by the Gods" not in when
    assert "Guided Strike" not in when  # (Brett's Roll Audit comment, Nov 10: chosen with the to-hit, so a pill there)
    guided = next(m for m in maul["modifiers"] if m.get("short") == "Guided Strike")
    assert guided["when"] == "after_roll" and guided["adds"] == "10"
    # (what it goes with is the rules book's `with`, matched against the attack's traits: no reading of words)
    nn = sheet("no_name")
    dart = next(o for o in options(nn, set()) if o["name"] == "Dart")
    assert roll_plan.traits(nn, dart, "weapon") == {"weapon", "melee_weapon", "finesse", "item:dart"}  # (a thrown weapon is a melee weapon)
    assert roll_plan.applies({"with": ["melee_weapon", "unarmed"]}, {"unarmed"}) and not roll_plan.applies({"with": ["spell"]}, {"weapon"})
    assert roll_plan.applies({}, {"spell"})  # (no `with`: any attack)


def test_a_spell_that_only_adds_to_hits_rolls_that_damage():
    """The every-roll test (Nov 10): Hunter's Mark's and Absorb Elements' Roll had nothing to roll, and askdnd refused it."""
    e = roll_plan.effects(roll_plan.rr.spell("Hunter's Mark"), sheet("no_name"), "Hunter's Mark", False)
    assert e["effects"][0]["on"] == "rider" and e["effects"][0]["at"] == {"1": {"parts": ["1d6 force"], "count": 1, "text": "1d6 force"}}


def test_healing_that_only_heals_yourself_says_so(plans):
    """Brett's Roll Audit comment (Nov 10): the plan of a heal only its roller takes carries `self`, so its roll offers
    Apply to for that character alone."""
    meta = next(p for p in roll_plan.plans(sheet("cole")) if p["name"] == "Uncanny Metabolism")
    from app.character_views import option_rolls, options
    o = next(o for o in options(sheet("cole"), set()) if o["name"] == "Uncanny Metabolism")
    import json as _json
    plan = _json.loads(option_rolls(o)[-1]["attrs"]["plan"])
    assert plan["self"] is True and meta["heal"]
    assert roll_plan.button("heal", "Hit Point Die", "", "1d8+1", self_only=True)["self"] is True
    assert "self" not in roll_plan.button("heal", "Healing Word", "", "2d4+4")


def test_a_rider_with_a_kind_is_something_the_card_can_press(plans):
    """Riders on a Hit (Brett, Nov 10, docs/mockups/rider-actions/): a rider is one of a few kinds the card plays (adds
    dice, asks for a save, changes the damage), with what it costs; the rest stay words."""
    strike = {r["name"]: r.get("act") for r in by(plans, "no_name", "Unarmed Strike")["riders"]}
    stun = strike["Stunning Strike"]
    assert stun["kind"] == "save" and stun["save"] == "Con" and isinstance(stun["dc"], int)
    assert stun["spend"]["name"] == "Focus Points" and stun["spend"]["field"].startswith("uses:") and stun["spend"]["left"] >= 0
    assert strike["Empowered Strikes"] == {"kind": "change", "type": "force"}
    maul = next(p for p in plans["big_c"] if p["name"].startswith("Hammer of Thunderbolts"))
    acts = {r["name"]: r.get("act") for r in maul["riders"]}
    assert acts["Savage Attacker"] == {"kind": "change", "twice": True}
    smite = acts["Divine Smite"]  # a spell cast right after a hit (its recipe's on_hit): its dice at the slots it can use
    assert smite["kind"] == "dice" and smite["cast"]["time"] == "Bonus Action" and smite["cast"]["key"] == "spell:Divine Smite"
    levels = {str(w["level"]) for w in smite["cast"]["ways"]}
    assert levels and set(smite["rolls"]["effects"][0]["at"]) <= levels | {"1"}
    assert smite["rolls"]["effects"][0]["at"]["2"]["parts"] == ["3d8 radiant"]
    assert roll_plan.rider_act({}, {"kind": "words"}) is None and roll_plan.rider_act({}, {"kind": "save", "dc": "x"}) is None


def test_what_adds_to_a_spells_damage_is_offered_where_it_applies():
    """Brett, Nov 10 (what's left to complete rolls): a modifier to spell damage (a Chromatic Dragon-Touched Focus, marked
    by its player: a d6 when a slot is used on acid, cold, fire, lightning or poison damage) is on those spells' plans,
    never a cantrip's or another damage type's; a type the caster picks (Chromatic Orb) counts."""
    s = sheet("trah")
    focus = next(i for i in s["inventory"] if "Dragon-Touched" in i["name"])
    s["_item_choices"] = {focus["key"].split(":", 1)[1]: "Chromatic"}
    got = {p["name"]: [m["name"] for m in p["modifiers"] if m["when"] == "on_damage"] for p in roll_plan.plans(s)}
    assert all(got[n] == ["Dragon-Touched Focus: Chromatic"] for n in ("Fireball", "Burning Hands", "Chromatic Orb"))
    assert got["Fire Bolt"] == [] and got["Magic Missile"] == [] and got["Raulothim's Psychic Lance"] == []
    assert not any(m["when"] == "on_damage" for p in roll_plan.plans(sheet("trah")) for m in p["modifiers"])  # (unmarked: none)


def test_healing_that_grows_with_the_slot_is_a_pill_at_each_level():
    """Disciple of Life (Life Domain, level 3; Nov 13, a book-coverage gap filled): a healing spell cast with a slot heals
    2 + the slot's level more; the plan gives its amount at every level the spell can be cast at, so the card only
    looks up the one it's cast at. Never on a spell's damage, never on a cantrip."""
    add = {"name": "Disciple of Life", "when": "on_heal", "to": ["spell healing"], "amount": "2+{slot}", "slot": True}
    heals = {"level": 1, "types": set(), "damages": False, "heals": True}
    (m,) = roll_plan.modifiers_for({}, "", heals, adds=[add])
    assert m["adds"] == "+3" and m["adds_at"]["1"] == "+3" and m["adds_at"]["5"] == "+7" and m["adds_at"]["9"] == "+11"
    assert roll_plan.modifiers_for({}, "", {"level": 3, "types": {"fire"}, "damages": True, "heals": False}, adds=[add]) == []
    assert roll_plan.modifiers_for({}, "", {**heals, "level": 0}, adds=[add]) == []
    dice = {**add, "amount": "1d4+2+{slot}"}
    assert roll_plan.modifiers_for({}, "", {**heals, "level": 3}, adds=[dice])[0]["adds_at"]["3"] == "1d4+5"  # (dice stay dice)


def test_a_bonus_to_initiative_alone_reaches_only_initiative():
    """Tandem Footwork (College of Dance, level 6; Nov 13, a book-coverage gap filled): a bonus to Initiative alone is a
    pill on the Initiative roll (its plan asks for the context's `initiative` modifiers, a check's and its own), never on
    another check."""
    sheet = {"classes": [{"name": "Bard", "level": 6, "subclass": "College of Dance"}], "proficiency_bonus": 3,
             "features": [{"name": "Bardic Inspiration"}, {"name": "Tandem Footwork"}], "actions": [], "spells": [], "inventory": []}
    names = lambda ms: {m["name"] for m in ms}
    assert "Tandem Footwork" in names(roll_plan.modifiers_for(sheet, "initiative"))
    assert "Tandem Footwork" not in names(roll_plan.modifiers_for(sheet, "check"))
    (m,) = [m for m in roll_plan.modifiers_for(sheet, "initiative") if m["name"] == "Tandem Footwork"]
    assert m["adds"] == "1d8" and m["pressed"] is False  # (the Bardic die at level 6; spending a use is the player's choice)


def test_green_flame_blade_strikes_with_the_weapon():
    """Issue 285: it rolled a spell attack (+6) and only its fire. It's an attack with a melee weapon: that weapon's to-hit
    and damage, the fire after it from level 5, and what goes with a weapon's hit."""
    s = sheet("big_c")
    maul = max((a for a in s["attacks"] if a["key"] != "attack:unarmed"), key=lambda a: int(a["to_hit"]))
    o = next(o for o in options(s) if o["key"] == "spell:Green-Flame Blade")
    assert o["hit"] == maul["to_hit"] and maul["name"] in o["meta"] and o["need"] is None  # (the weapon is its component)
    hit = o["rolls"]["hit"]["effects"]
    assert [e["at"]["0"]["parts"] for e in hit] == [[maul["damage"], "1d8 fire"]]
    assert "Divine Smite" in {r["name"] for r in o["plan"]["riders"]}
    sp = next(x for x in s["spells"] if x["key"] == o["key"])
    row = spellbook._entry(sp, s, 0)  # (the Spell Book's row plays the same roll; its average stays the spell's own dice)
    assert row["attack"] == o["hit"] and row["rolls"] == o["rolls"] and row["avgs"][0]["dice"] == "1d8 fire"
    recipe = roll_plan.with_weapon(s, sp, roll_plan.rr.spell(sp["name"]))[1]
    at = [roll_plan.at_level(recipe, recipe["events"][0], 0, lv)["parts"] for lv in (4, 5, 11)]
    assert at == [[maul["damage"]], [maul["damage"], "1d8 fire"], [maul["damage"], "2d8 fire"]]


def test_green_flame_blade_without_a_weapon_has_no_attack():
    s = sheet("big_c")
    s["attacks"] = [a for a in s["attacks"] if a["key"] == "attack:unarmed"]
    o = next(o for o in options(s) if o["key"] == "spell:Green-Flame Blade")
    assert o["hit"] == "" and not o["plan"]["attack"]  # (nor the spell attack in its place)


def test_green_flame_blade_takes_the_better_of_two_weapons_that_hit_alike():
    s = sheet("big_c")
    maul = next(a for a in s["attacks"] if a["name"] == max((x for x in s["attacks"] if x["key"] != "attack:unarmed"), key=lambda a: int(a["to_hit"]))["name"])
    weaker = {**maul, "damage": "1d4+8 bludgeoning"}
    s["attacks"] = [weaker, maul]
    o = next(o for o in options(s) if o["key"] == "spell:Green-Flame Blade")
    assert o["rolls"]["hit"]["effects"][0]["at"]["0"]["parts"][0] == maul["damage"]


def test_green_flame_blade_says_one_to_hit_and_how_its_damage_adds_up():
    """The side panel's Attack line and its Roll button agree, and Show the Math breaks the weapon's part down as its own
    row does, the fire from the rules after it."""
    from types import SimpleNamespace

    from app import character_views, roll_math

    s = sheet("big_c")
    d = character_views.detail(s, "spell:Green-Flame Blade")
    assert d["x"]["attack"] == d["roll"]["hit"] == d["opt"]["hit"]
    o = d["opt"]
    weapon = next(a for a in s["attacks"] if a["name"] == o["weapon"]["name"])
    math = roll_math.option_math(s, o, o["plan"])
    flat = sum(r["n"] for r in roll_math.rows(weapon["damage_parts"]) if not isinstance(r["n"], str))
    rolled = SimpleNamespace(dice=[1, 5, 4], modifier=flat, extras=[], total=10 + flat, crit=False, formula="", parts=[
        {"label": "", "kind": "bludgeoning", "formula": f"2d6{flat:+d}", "dice": [1, 5], "total": 6 + flat},
        {"label": "", "kind": "fire", "formula": "1d8", "dice": [4], "total": 4}])
    got = roll_math.dice_lines(rolled, math)["rows"]
    assert sum(r["n"] for r in got) == 10 + flat and got[0]["n"] == 6 and got[0]["src"] == "sheet"
    assert [r["n"] for r in got[1:-1]] == [r["n"] for r in roll_math.rows(weapon["damage_parts"]) if not isinstance(r["n"], str)]
    assert got[-1]["n"] == 4 and got[-1]["src"] == "rules"


def test_a_vicious_weapon_adds_its_dice_to_every_hit(plans):
    """Issue 514 (Jan 1): the rule was looked for as "Vicious Weapon", D&D Beyond names the item for its weapon."""
    def adds(s: dict, weapon: str) -> list:
        o = next(o for o in planned(s, options(s, set())) if o["name"] == weapon)
        return [(m["adds"], m["when"], m["pressed"]) for m in o["plan"]["modifiers"] if m["name"] == "Vicious Weapon"]

    from app.character_views import options, planned

    s = sheet("no_name")
    assert adds(s, "Vicious Quarterstaff") == [("2d6", "on_hit", True)]
    assert adds(s, "Dart") == adds(s, "Unarmed Strike") == []  # (only the weapon it's on)
    for own in ("isLegacy", "isHomebrew"):  # (the 2014 one: extra damage on a natural 20 only; a homebrew one, whatever it says)
        raw = json.loads((ROOT / "tests" / "fixtures" / "ddb" / "no_name.json").read_text())["data"]
        next(i for i in raw["inventory"] if i["definition"]["name"] == "Vicious Quarterstaff")["definition"][own] = True
        assert adds(ddb.parse_character(ddb.sanitize(raw)), "Vicious Quarterstaff") == []
        staff = next(i for i in raw["inventory"] if i["definition"]["name"] == "Vicious Quarterstaff")
        book = json.loads(json.dumps(staff)) | {"id": 1}  # (the book's own beside it: only that one has the dice)
        book["definition"] |= {"name": "Vicious Mace", own: False}
        raw["inventory"].append(book)
        both = ddb.parse_character(ddb.sanitize(raw))
        assert adds(both, "Vicious Quarterstaff") == [] and adds(both, "Vicious Mace") == [("2d6", "on_hit", True)]


@pytest.mark.parametrize("level, dice", [(3, "2d8"), (8, "2d8"), (9, "3d8"), (20, "3d8")])
def test_the_eldritch_cannon_grows_with_explosive_cannon(level, dice):
    """Issue 515 (Jan 1): Explosive Cannon adds a d8 to the cannon's damage at Artificer 9."""
    from app import roll_recipes as rr

    s = {"classes": [{"name": "Artificer", "level": level, "subclass": "Artillerist"}], "abilities": []}
    for name, kind in (("Flamethrower", "fire"), ("Force Ballista", "force")):
        part = rr.feature(f"Eldritch Cannon: {name}")["events"][0]["parts"][0]
        assert roll_plan.fill(part, s) == f"{dice} {kind}"


def test_spells_against_the_2024_words():
    """Issues 516 to 518 (Jan 1), each read against the 2024 Player's Handbook."""
    from app import roll_recipes as rr
    from app import rules_book

    for name in ("Wrathful Smite", "Staggering Smite"):  # (the save is against the condition, never the damage)
        e, = rr.spell(name)["events"]
        assert e["on"] == "auto" and "save" not in e and e["upcast"] == ["1d6"]
    storm, = rr.spell("Jallarzi's Storm of Radiance")["events"]
    assert storm["upcast"] == ["1d10", "1d10"]  # (Radiant and Thunder both grow)
    hit, later = rr.spell("Witch Bolt")["events"]
    assert (hit["on"], hit["upcast"]) == ("hit", ["1d12"])
    assert later["on"] == "auto" and not later.get("upcast")  # (no attack roll, and only the first damage grows)
    resist, = rules_book.entry("spell", "Resistance")["adds"]
    assert (resist["when"], resist["reduces"]) == ("damage_taken", "1d4") and "save" not in resist["to"]


def test_damage_that_always_lands_isnt_played_as_a_save(plans):
    """Issue 516 (the independent review, Jan 1): the recipe rolls the damage whatever the save does (Cole's Heat Metal, the
    smites), while D&D Beyond lists the save: the card rolls it at once and says the save beside it."""
    from app import roll_recipes as rr

    p = by(plans, "cole", "Heat Metal")
    assert p["save"] is None and p["steps"] == ["damage", "apply"] and p["effect_save"]["ability"] == "Con"
    rolls = roll_plan.effects(rr.spell("Heat Metal"), sheet("cole"), "Heat Metal", False)
    for got in (roll_plan.button("damage", "Heat Metal", plan=p, rolls=rolls), roll_plan.button("damage", "Heat Metal", save="Con 15", rolls=rolls)):
        assert got["play"] == "single" and "save" not in got and "Con save (DC 15)" in got["notes"][-1]
    smite = roll_plan.button("damage", "Wrathful Smite", save="Wis 14", rolls=roll_plan.effects(rr.spell("Wrathful Smite"), {}, "Wrathful Smite", False))
    assert smite["play"] == "single" and len(smite["notes"]) == 1
    ball = roll_plan.button("damage", "Fireball", save="Dex 15", rolls=roll_plan.effects(rr.spell("Fireball"), {}, "Fireball", False))
    assert ball["play"] == "save" and ball["save"]["success"] == "half"
    unread = roll_plan.button("damage", "Its own", save="Dex 15", rolls={**rolls, "unchecked": True})
    assert unread["play"] == "save"  # (D&D Beyond's own data, not read against the book: its save stays)
