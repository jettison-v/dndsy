"""D&D Beyond parsing, against saved public character JSON (tests/fixtures/ddb).
No network: fixtures were saved with scripts/ddb_fixture.py."""

import io
import json
import urllib.error
from pathlib import Path

import pytest

from app import ddb

FIXTURES = Path(__file__).parent / "fixtures" / "ddb"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())["data"]


@pytest.fixture(scope="module")
def cole():
    return ddb.parse_character(load("cole"))


@pytest.fixture(scope="module")
def no_name():
    return ddb.parse_character(load("no_name"))


@pytest.fixture(scope="module")
def big_c():
    return ddb.parse_character(load("big_c"))


def by_name(items, name):
    return next(x for x in items if x["name"] == name)


def test_identity_and_multiclass(cole):
    assert cole["name"] == "Cole Lockhard" and cole["species"] == "Wood Elf" and cole["background"] == "Wayfarer"
    assert cole["classes"] == [
        {"name": "Druid", "level": 6, "subclass": "Circle of the Moon"},
        {"name": "Monk", "level": 2, "subclass": ""},
    ]
    assert cole["level"] == 8 and cole["proficiency_bonus"] == 3
    assert cole["sheet_url"] == "https://www.dndbeyond.com/characters/75423618"


# Expected numbers below are what D&D Beyond's own sheet showed for these characters
# on 2026-10-16 (checked side by side), not what we think the rules say.


def test_ability_scores_follow_d_and_d_beyond(cole, big_c):
    scores = {a["short"]: (a["score"], a["label"]) for a in cole["abilities"]}
    # Legacy Wood Elf increases are ignored because the 2024 Wayfarer background gives them
    assert scores["Wis"] == (19, "+4")  # 15 + War Caster + Wayfarer (+2/+1)
    assert scores["Dex"] == (15, "+2")  # 13 + Manual of Quickness of Action (equipped)
    # Belt of Hill Giant Strength sets 21; Hammer of Thunderbolts stacks +4 on top
    assert by_name(big_c["abilities"], "Strength")["score"] == 25


def test_hp_ac_speed(cole, no_name, big_c):
    assert cole["armor_class"] == 16  # Monk Unarmored Defense: 10 + Dex + Wis
    assert cole["initiative"] == "+3"  # Dex +2, Luckstone +1 (counted once)
    assert cole["speed"]["walk"] == 45  # Fleet of Foot 35 + Unarmored Movement 10
    assert cole["hit_points"]["max"] == 51
    assert no_name["hit_points"]["max"] == 75  # includes Tough (+2 per level)
    assert big_c["armor_class"] == 19  # plate 18 + Defense fighting style
    assert big_c["speed"]["walk"] == 30  # Unarmored Movement doesn't apply to Monks only; Big C isn't one


def test_multiclass_saves_come_from_the_first_class_only(cole, big_c):
    saves = {s["short"]: s for s in cole["saves"]}
    assert saves["Wis"]["proficient"] and saves["Int"]["proficient"]
    assert not saves["Str"]["proficient"] and not saves["Dex"]["proficient"]  # Monk was the second class
    assert saves["Wis"]["label"] == "+8"  # +4 Wis, +3 proficiency, +1 Luckstone
    big = {s["short"]: s for s in big_c["saves"]}
    assert big["Cha"]["proficient"] and not big["Con"]["proficient"]  # Sorcerer was the second class
    assert big["Str"]["label"] == "+10"  # +7 Str, +3 Aura of Protection  # Aura of Protection adds Cha to every save


def test_spell_slots_single_multiclass_and_pact(cole, no_name, big_c):
    assert [(s["level"], s["max"]) for s in cole["spell_slots"]["slots"]] == [(1, 4), (2, 3), (3, 3)]
    assert big_c["spell_slots"]["slots"][2] == {"level": 3, "max": 2, "used": 0}  # Paladin 6 + Sorcerer 2 = caster level 5
    assert no_name["spell_slots"]["slots"] == [] and no_name["spell_slots"]["pact"] == {"level": 1, "max": 2, "used": 0}
    assert [{k: c[k] for k in ("class", "ability", "save_dc", "attack")} for c in cole["spellcasting"]] == [
        {"class": "Druid", "ability": "Wisdom", "save_dc": 15, "attack": "+7"}]
    assert cole["spellcasting"][0]["dc_parts"] == [("Base", 8), ("Proficiency Bonus", 3), ("Wisdom modifier", 4)]


def test_spells_detail(cole, big_c):
    heat = by_name(cole["spells"], "Heat Metal")
    assert heat["level"] == 2 and heat["concentration"] and not heat["ritual"] and heat["prepared"]
    assert heat["components"] == ["V", "S", "M"] and heat["range"] == "60 ft" and heat["casting_time"] == "Action"
    assert heat["duration"] == "Concentration, up to 1 minute" and heat["material"]
    assert by_name(cole["spells"], "Water Breathing")["ritual"]
    assert by_name(cole["spells"], "Healing Word")["casting_time"] == "Bonus action"
    assert by_name(cole["spells"], "Absorb Elements")["casting_time"] == "Reaction"
    assert by_name(cole["spells"], "Mending")["casting_time"] == "1 minute"
    rebuke = by_name(big_c["spells"], "Hellish Rebuke")  # free once per Long Rest, or with a slot
    assert rebuke["uses"]["max"] == 1 and rebuke["uses"]["reset"] == "Long Rest" and rebuke["uses_slot"]
    agathys = by_name(big_c["spells"], "Armor of Agathys")  # listed twice on D&D Beyond; shown once
    assert agathys["always_prepared"] and agathys["sources"] == ["Paladin", "Class feature"]
    assert len([s for s in big_c["spells"] if s["name"] == "Armor of Agathys"]) == 1


def test_resources_and_what_restores_them(cole, no_name):
    wild = by_name(cole["actions"], "Wild Shape")
    assert wild["activation"] == "Bonus action" and wild["uses"]["max"] == 3 and wild["uses"]["reset"] == "Long Rest"
    focus = by_name(cole["actions"], "Focus Points")
    assert focus["uses"]["max"] == 2 and focus["uses"]["reset_phrase"] == "back after a Short or Long Rest"
    assert by_name(no_name["actions"], "Focus Points")["uses"]["max"] == 6
    assert by_name(cole["actions"], "Luck Points")["uses"]["max"] == 3  # = proficiency bonus
    names = [r["name"] for r in cole["resources"]]
    assert names[0] == "Wild Shape" and "Focus Points" in names and names[-1] == "Spell slots"


def test_features_skip_headings_and_future_levels(cole):
    names = {(f["name"], f["source"]) for f in cole["features"]}
    assert ("Wild Shape", "Druid") in names and ("Circle Forms", "Circle of the Moon") in names
    assert ("Fey Ancestry", "Wood Elf") in names and ("War Caster", "Feat") in names
    assert not any(n in {"Core Druid Traits", "Druid Subclass", "Age", "Size", "Archdruid"} for n, _ in names)
    wild = next(f for f in cole["features"] if f["name"] == "Wild Shape")
    assert "<" not in wild["text"] and wild["summary"]


def test_inventory_magic_items_attunement_and_charges(cole, big_c):
    ring = by_name(cole["inventory"], "Ring of Invisibility")
    assert ring["magic"] and ring["equipped"] and ring["attunement"] == "attuned" and ring["rarity"] == "Legendary"
    armor = by_name(cole["inventory"], "Demon Armor")
    assert armor["attunement"] == "required" and armor["in"] == "Bag of Holding" and not armor["equipped"]
    assert sorted(cole["attuned"]) == ["Ring of Invisibility", "Stone of Good Luck (Luckstone)"]
    hammer = by_name(big_c["inventory"], "Hammer of Thunderbolts (Maul)")
    assert hammer["charges"]["max"] == 5 and hammer["charges"]["reset"] == "Dawn" and hammer["damage"] == "2d6 Bludgeoning"
    assert by_name(cole["inventory"], "Potion of Healing")["quantity"] == 2
    assert cole["currency"]["gp"] == 654


def test_wild_shape_forms(cole):
    bear = by_name(cole["creatures"], "Polar Bear")
    assert bear["group"] == "Wild Shape form" and bear["cr"] == "2" and bear["hit_points"] == 42


def test_proficiencies_and_skills(cole):
    p = cole["proficiencies"]
    assert "Shields" in p["armor"] and "Elvish" in p["languages"] and "Darkvision 60 ft" in p["senses"]
    # Shortbow is covered by Simple Weapons; Scimitar is listed as a Monk weapon
    assert p["weapons"] == ["Longbow", "Longsword", "Scimitar", "Shortsword", "Simple Weapons"]
    assert by_name(cole["skills"], "Perception")["label"] == "+8" and cole["passive_perception"] == 18
    assert by_name(cole["skills"], "Arcana")["label"] == "+5"  # Magician: + Wis modifier, + Luckstone


def test_sanitize_drops_player_notes_but_keeps_the_backstory():
    """A standing rule (CLAUDE.md › Privacy, Brett 2026-10-17): of D&D Beyond's Notes tab only the backstory is stored
    (everyone sees it); allies, enemies, organizations and other notes never are."""
    raw = {"name": "X", "notes": {"backstory": "Born at sea.", "allies": "secret", "otherNotes": "secret"},
           "traits": {"bonds": "My ship."},
           "characterValues": [{"typeId": 9, "value": "secret item note"}, {"typeId": 8, "value": "Custom name"}]}
    clean = ddb.sanitize(raw)
    assert "secret" not in json.dumps(clean) and clean["characterValues"] == [{"typeId": 8, "value": "Custom name"}]
    assert clean["notes"] == {"backstory": "Born at sea."} and clean["traits"] == {"bonds": "My ship."}
    for name in ("cole", "no_name", "big_c", "trah"):  # fixtures hold none of the player's writing (they're in git)
        data = load(name)
        assert "notes" not in data and "traits" not in data
        assert not [v for v in data["characterValues"] if v["typeId"] == 9]
        assert not [c for c in data["customItems"] if "notes" in c]


def test_sanitize_keeps_only_which_items_have_notes():
    """A standing rule (CLAUDE.md › Privacy): the stored copy of a sheet keeps only which items have notes; the notes
    themselves live in character_item_notes."""
    raw = {"name": "X", "inventory": [{"id": 7, "definition": {"name": "Flask"}}],
           "characterValues": [{"typeId": 9, "valueId": 7, "value": "secret item note"}],
           "customItems": [{"id": 1, "name": "Egg", "description": "Golden.", "notes": "secret custom note"}]}
    clean = ddb.sanitize(raw)
    assert "secret" not in json.dumps(clean) and clean["customItems"][0]["description"] == "Golden."
    assert clean["noteItemIds"] == ["custom:1", "item:7"]
    # The notes themselves are taken out separately (stored in character_item_notes, never in git)
    assert ddb.item_notes(raw) == [{"ref": "item:7", "name": "Flask", "note": "secret item note"},
                                   {"ref": "custom:1", "name": "Egg", "note": "secret custom note"}]


def test_custom_and_changed_items_are_marked(cole):
    items = {x["name"]: x for x in cole["inventory"]}
    egg = items["Golden Dragon Egg"]
    assert egg["custom"] and egg["key"].startswith("custom:") and egg["type"] == "Custom item" and not egg["changes"]
    mask = items["Mind Control Mask"]
    assert mask["text"] == "" and "Trah analysized" not in json.dumps(cole)  # (its description is the player's writing: not saved, Nov 9; nor its note)
    flask = items["Flask (blessed water)"]
    assert not flask["custom"] and flask["base_name"] == "Flask"
    assert flask["changes"] == ["Renamed (the D&D Beyond item is Flask)", "Has a note from the player (below)"]
    assert items["Ruby"]["changes"] == ["Other details changed on D&D Beyond (such as cost or weight)"]
    assert not items["Bag of Holding"]["changes"] and not items["Bag of Holding"]["custom"]


def test_a_custom_item_is_listed_once_where_it_is():
    """Brett, Nov 9: Trah's custom items showed twice. D&D Beyond now also lists each custom item as an inventory row
    (its definition marked isCustomItem, with the custom item's id); askdnd lists it once, as the custom item, in the
    bag that row puts it in. Two real Blankets stay two."""
    data = load("trah")
    bag = next(i for i in data["inventory"] if (i.get("definition") or {}).get("isContainer"))
    rows = [{"id": 9_000_000 + n, "definitionId": 0, "quantity": c.get("quantity") or 1, "equipped": n == 0,
             "containerEntityId": bag["id"] if n == 1 else data["id"],
             "definition": {"id": c["id"], "name": c["name"], "isCustomItem": True, "filterType": None, "description": None}}
            for n, c in enumerate(data["customItems"])]
    sheet = ddb.parse_character({**data, "inventory": data["inventory"] + rows})
    names = [x["name"] for x in sheet["inventory"]]
    for c in data["customItems"]:
        assert names.count(c["name"].strip()) == 1, c["name"]
    second = next(x for x in sheet["inventory"] if x["name"] == data["customItems"][1]["name"].strip())
    assert second["custom"] and second["key"] == f"custom:{data['customItems'][1]['id']}" and second["in"] == bag["definition"]["name"]
    assert next(x for x in sheet["inventory"] if x["name"] == data["customItems"][0]["name"].strip())["equipped"]
    assert names.count("Blanket") == 2


def test_portrait_comes_from_d_and_d_beyond_only(cole):
    assert cole["portrait"].startswith("https://www.dndbeyond.com/avatars/")
    assert ddb.parse_character({**load("cole"), "decorations": {"avatarUrl": "https://evil.example/x.png"}})["portrait"] == ""


def test_spell_lists_match_d_and_d_beyond(cole, no_name):
    trah = ddb.parse_character(load("trah"))
    moon = by_name(cole["spells"], "Moonbeam")  # Circle of the Moon spell, fetched separately
    assert moon["always_prepared"] and moon["sources"] == ["Druid"]
    assert {"Starry Wisp", "Conjure Animals", "Cure Wounds"} <= {s["name"] for s in cole["spells"]}
    names = {s["name"] for s in no_name["spells"]}
    assert "Enlarge/Reduce" not in names  # from a Potion of Growth that isn't equipped
    trah_names = {s["name"] for s in trah["spells"]}
    assert "Fireball" in trah_names and "Knock" not in trah_names  # a wizard's unprepared spellbook spells
    assert "Mage Hand" in trah_names  # cantrips are always shown


def test_unknown_format_raises_ddb_error():
    with pytest.raises(ddb.DdbError):
        ddb.parse_character({"id": 1})
    assert ddb.parse_character({"name": "X", "classes": "not a list"})["classes"] == []
    with pytest.raises(ddb.DdbError, match="format may have changed"):
        ddb.parse_character({"name": "X", "inventory": [None, 3]})
    minimal = ddb.parse_character({"name": "Bare"})  # missing sections are blanks, not errors
    assert minimal["level"] == 1 and minimal["spells"] == [] and minimal["armor_class"] == 10


def test_ddb_id_from_links():
    assert ddb.ddb_id_from("https://www.dndbeyond.com/characters/75423618") == "75423618"
    assert ddb.ddb_id_from("dndbeyond.com/profile/Jettison/characters/75423618/builder") == "75423618"
    assert ddb.ddb_id_from(" 75423618 ") == "75423618"
    assert ddb.ddb_id_from("https://example.com/characters/1") is None


def test_fetch_errors_are_friendly(monkeypatch):
    def private(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))

    monkeypatch.setattr(ddb.urllib.request, "urlopen", private)
    with pytest.raises(ddb.DdbError, match="private"):
        ddb.fetch_character_json("1")

    def timeout(req, timeout):
        raise TimeoutError

    monkeypatch.setattr(ddb.urllib.request, "urlopen", timeout)
    with pytest.raises(ddb.DdbError, match="too long"):
        ddb.fetch_character_json("1")

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen = {}

    def ok(req, timeout):
        seen["ua"], seen["timeout"], seen["url"] = req.get_header("User-agent"), timeout, req.full_url
        return Resp(json.dumps({"success": True, "data": {"id": 1, "name": "Pat"}}).encode())

    monkeypatch.setattr(ddb.urllib.request, "urlopen", ok)
    assert ddb.fetch_character_json("1")["name"] == "Pat"
    assert seen["ua"].startswith("askdnd/") and seen["timeout"] == ddb.TIMEOUT_SECONDS
    # (custom items, as the extension's read has them: otherwise reads alternating with it log them removed, then added)
    assert seen["url"].endswith("/character/1?includeCustomItems=true")
    monkeypatch.setattr(ddb.urllib.request, "urlopen", lambda req, timeout: Resp(b"<html>maintenance</html>"))
    with pytest.raises(ddb.DdbError, match="isn't character data"):
        ddb.fetch_character_json("1")


def test_fetch_character_adds_always_prepared_spells_and_tolerates_failure(monkeypatch):
    base = {"id": 1, "name": "Pat", "classes": [{"level": 6, "definition": {"id": 10}, "subclassDefinition": {"id": 20}}]}
    monkeypatch.setattr(ddb, "fetch_character_json", lambda _id, timeout=ddb.TIMEOUT_SECONDS: dict(base))

    def extra(url, timeout):
        if "classId=10" in url:
            raise OSError("down")
        return {"success": True, "data": [{"definition": {"name": "Moonbeam", "level": 2}}]}

    monkeypatch.setattr(ddb, "_get_json", extra)
    data = ddb.fetch_character("1")
    assert data["askdnd"]["alwaysPreparedSpells"] == {"20": [{"definition": {"name": "Moonbeam", "level": 2}}]}


def test_attacks_match_d_and_d_beyond(cole, no_name, big_c):
    trah = ddb.parse_character(load("trah"))
    got = {(s["name"], a["name"]): (a["to_hit"], a["damage"]) for s in (cole, no_name, big_c, trah) for a in s["attacks"]}
    assert got[("Cole Lockhard", "Unarmed Strike")] == ("+6", "1d6+3 bludgeoning")  # Martial Arts die + Insignia of Claws
    assert got[("NaN", "Vicious Quarterstaff")] == ("+7", "1d8+4 bludgeoning")  # Monk weapon uses the Martial Arts die
    assert got[("NaN", "Dart")] == ("+7", "1d4+4 piercing")
    assert got[("Cecilas Steiner", "Hammer of Thunderbolts (Maul)")] == ("+11", "2d6+8 bludgeoning")  # +1 weapon
    assert got[("Cecilas Steiner", "Unarmed Strike")] == ("+10", "8 bludgeoning")
    assert got[("Trah Belosity", "Shortsword")] == ("+5", "1d6+2 piercing")


def test_archery_and_dueling_are_in_the_weapons_numbers():
    """Issue 519 (Jan 1): +2 to hit with a Ranged weapon, +2 damage with a melee weapon that isn't Two-Handed, each said
    where the number's worked out; one with a condition of its own is left to the player."""
    def attacks(name: str, *mods) -> dict:
        data = load(name)
        data = data.get("data", data)
        data["modifiers"]["class"] = [*data["modifiers"]["class"], *({"componentId": 0, **m} for m in mods)]
        return {a["name"]: a for a in ddb.parse_character(data)["attacks"]}

    archery = {"type": "bonus", "subType": "ranged-weapon-attacks", "value": 2}
    dueling = {"type": "damage", "subType": "one-handed-melee-attacks", "value": 2}
    was, got = attacks("no_name"), attacks("no_name", archery, dueling)
    numbers = {n: (a["to_hit"], a["damage"]) for n, a in got.items()}
    assert (was["Dart"]["to_hit"], was["Dart"]["damage"]) == ("+7", "1d4+4 piercing")
    assert numbers["Dart"] == ("+9", "1d4+4 piercing") and got["Dart"]["hit_parts"][-1][1] == 2  # (a Ranged weapon)
    assert numbers["Vicious Quarterstaff"] == ("+7", "1d8+6 bludgeoning") and got["Vicious Quarterstaff"]["damage_parts"][-1][1] == 2
    assert got["Unarmed Strike"] == was["Unarmed Strike"]
    maul = "Hammer of Thunderbolts (Maul)"
    assert attacks("big_c", archery, dueling)[maul] == attacks("big_c")[maul]  # (Two-Handed)
    assert attacks("no_name", *({**m, "restriction": "while standing still"} for m in (archery, dueling))) == was


def test_spell_attacks_saves_and_cantrip_scaling(cole, no_name):
    wisp = by_name(cole["spells"], "Starry Wisp")
    assert wisp["attack"] == "+7" and wisp["damage"] == "2d8 radiant"  # cantrip at level 8: two dice
    assert by_name(cole["spells"], "Moonbeam")["save"] == "Con 15"
    assert by_name(cole["spells"], "Healing Word")["healing"] == "2d4"
    assert by_name(no_name["spells"], "Eldritch Blast")["damage"] == "1d10 force"  # adds beams instead of dice
    assert "Healing" in by_name(cole["spells"], "Healing Word")["tags"]


def test_situational_rules_and_save_notes(cole):
    texts = {x["text"]: x for x in cole["situational"]}
    charmed = texts["Advantage on saving throws against being charmed"]
    assert charmed["kind"] == "advantage" and charmed["source"] == "Fey Ancestry"
    assert "Advantage on Constitution saving throws that you make to maintain Concentration" in texts
    assert texts["Immune to magical sleep"]["kind"] == "immunity"
    absorb = next(x for x in cole["situational"] if x["key"] == "spell:Absorb Elements")
    assert absorb["kind"] == "reaction" and "acid, cold, fire" in absorb["text"]
    assert cole["save_notes"] == ["Advantage on saving throws against being charmed"]
    assert {s["short"]: s["notes"] for s in cole["saves"]}["Con"] == ["Adv. to maintain Concentration"]


def test_items_usable_in_battle_and_keys(cole):
    potion = by_name(cole["inventory"], "Potion of Healing")
    assert potion["battle"] and potion["key"].startswith("item:")
    assert not by_name(cole["inventory"], "Bag of Holding")["battle"]
    assert all(x["key"] for x in cole["actions"] + cole["spells"] + cole["features"] + cole["creatures"])


def test_spellbook_for_the_planner(cole, big_c):
    trah = ddb.parse_character(load("trah"))
    druid = cole["spellbook"][0]
    states = {sp["name"]: sp["state"] for sp in druid["spells"]}
    assert states["Moonbeam"] == "always" and states["Heat Metal"] == "prepared" and states["Mending"] == "known"
    assert states["Barkskin"] == "available"  # on the Druid list, not prepared
    assert (druid["prepared_count"], druid["prepared_max"], druid["cantrips_count"], druid["cantrips_max"]) == (10, 10, 3, 3)
    wizard = trah["spellbook"][0]
    w = {sp["name"]: sp["state"] for sp in wizard["spells"]}
    assert w["Fireball"] == "prepared" and w["Knock"] == "spellbook" and wizard["spellbook"]
    paladin = big_c["spellbook"][0]
    assert {sp["name"]: sp["state"] for sp in paladin["spells"]}["Command"] == "always"  # Oath Spells
    assert (paladin["prepared_count"], paladin["prepared_max"]) == (4, 6)  # Oath Spells don't count toward the 6


def test_features_split_into_usable_and_always_on(cole):
    use = {f["name"]: f["use"] for f in cole["features"]}
    assert use["Wild Shape"] and use["Mask of the Wild"] and use["War Caster"] and use["Circle of the Moon Spells"]
    assert not use["Fleet of Foot"] and not use["Keen Senses"] and not use["Unarmored Defense"]


def test_dndbeyond_formulas_are_filled_in():
    v = {"classlevel": 6, "proficiency": 3, "modifier:wis": 4, "modifier:dex": 2, "scalevalue": "1d6"}
    r = ddb.render_template
    assert r("for {{(classlevel/2)@rounddown}} hours", v) == "for 3 hours"
    assert r("AC {{(13+modifier:wis)#unsigned}}", v) == "AC 17"
    assert r("AC {{10+modifier:dex+modifier:wis#unsigned}}", v) == "AC 16"
    assert r("regain {{scalevalue}}{{classlevel#signed}} HP", v) == "regain 1d6+6 HP"
    assert r("{{modifier:cha@min:1#unsigned}}", v) == "(see D&D Beyond)"  # unknown value: say so, don't guess
    assert r("CR {{(classlevel/3)@rounddown}}", v) == "CR 2" and r("{{(classlevel/4)@roundup}}", v) == "2"


def test_link_tags_with_a_display_name_show_only_that_name():
    assert ddb.html_to_text("until you finish a [rules]short rest;Short[/rules] or Long Rest") == "until you finish a Short or Long Rest"
    assert ddb.html_to_text("make two [rules]Unarmed Strike;Unarmed Strikes[/rules]") == "make two Unarmed Strikes"
    assert ddb.html_to_text("the [condition]Prone[/condition] condition") == "the Prone condition"


def test_vitals_explain_how_they_add_up(cole):
    sh = ddb._Sheet(load("cole"))
    ac = sh.armor_class_parts()
    assert ac["parts"] == [("No armor", 10), ("Dexterity modifier", 2), ("Unarmored Defense (Wisdom modifier)", 4)] and ac["total"] == 16
    speed = sh.speeds()
    assert speed["parts"] == [("Fleet of Foot (sets your base speed)", 35), ("Unarmored Movement", 10)] and speed["walk"] == 45
    assert sh.initiative_parts() == [("Dexterity modifier", 2), ("Stone of Good Luck (Luckstone)", 1)]
    hp = cole["hit_points"]
    assert sum(v for _, v in hp["parts"]) == hp["max"] == 51 and hp["parts"][1] == ("Constitution modifier (+1) × 8 levels", 8)
    for name in ("big_c", "no_name", "trah"):  # the parts always add up to the number shown
        s = ddb.parse_character(load(name))
        assert sum(v for _, v in s["hit_points"]["parts"]) == s["hit_points"]["max"]
        assert sum(v for _, v in s["speed"]["parts"]) == s["speed"]["walk"]
        assert sum(v for _, v in s["armor_parts"]["parts"]) == s["armor_class"] or s["armor_parts"]["notes"]


def test_skills_explain_how_they_add_up(cole):
    perception = by_name(cole["skills"], "Perception")
    assert perception["parts"] == [("Wisdom modifier", 4), ("Proficiency Bonus", 3), ("Stone of Good Luck (Luckstone)", 1)]
    for sk in cole["skills"]:
        assert sum(v for _, v in sk["parts"]) == sk["bonus"]


def test_advantages_carry_their_condition_and_source(cole):
    """D&D Beyond "advantage" modifiers become one list, each with what it's on, when, and where from."""
    by = {a["source"]: a for a in cole["advantages"]}
    war = by["War Caster"]
    assert (war["on"], war["target"], war["when"], war["from"]) == ("save", "con", "to maintain Concentration", "feat")
    assert war["text"] == "Advantage on Constitution saving throws to maintain Concentration · War Caster"
    fey = by["Fey Ancestry"]
    assert (fey["on"], fey["target"], fey["when"], fey["from"]) == ("save", "all", "against being charmed", "race")
    saves = {s["short"]: s for s in cole["saves"]}
    assert [a["source"] for a in saves["Con"]["adv"]] == ["War Caster"]  # only the Con save, not every save
    assert all(not s["adv"] for k, s in saves.items() if k != "Con")
    assert [a["source"] for a in cole["save_adv_all"]] == ["Fey Ancestry"]  # said once, for every save
    trah = ddb.parse_character(load("trah"))
    gnome = {s["short"]: [a["when"] for a in s["adv"]] for s in trah["saves"]}
    assert gnome["Int"] == gnome["Wis"] == gnome["Cha"] == [""] and gnome["Str"] == []  # Gnomish Cunning, always
    assert [(a["on"], a["from"]) for a in trah["initiative_adv"]] == [("initiative", "item")]


def test_bonuses_from_class_features_and_feats_are_kept_apart(cole):
    """What Wild Shape keeps: Primal Order (Magician) adds Wis to Arcana and Nature, named;
    the Luckstone (an item) and species traits aren't in kept_parts."""
    skills = {s["name"]: s for s in cole["skills"]}
    assert skills["Arcana"]["kept_parts"] == [("Magician", 4)]
    assert ("Magician", 4) in [tuple(p) for p in skills["Nature"]["parts"]]  # was "a feature"
    assert skills["Perception"]["kept_parts"] == []
    assert cole["initiative_kept"] == [] and cole["speed_kept"] == []  # Luckstone and Fleet of Foot don't carry


def test_unarmored_movement_adds_to_every_speed():
    """Brett's ruling: Unarmored Movement applies to all movement types, not just walking."""
    data = load("cole")
    data["modifiers"]["race"] = data["modifiers"]["race"] + [
        {"type": "set", "subType": "innate-speed-climb", "value": 30, "componentId": 0, "restriction": ""},
        {"type": "set", "subType": "innate-speed-swim", "value": None, "componentId": 0, "restriction": ""}]
    speed = ddb.parse_character(data)["speed"]
    assert speed["walk"] == 45 and speed["climb"] == 30 + 10  # a fixed climb speed gets the +10 too
    assert speed["swim"] == 45  # "equal to your Speed" already includes it, so not added twice


def test_a_classs_spell_list_is_read_once_for_a_while(monkeypatch):
    """Sentry ASKDND-V2-7 (2026-11-02): a character's read asked D&D Beyond for each class's lists every time, and
    requests waiting on them ran beta out of database connections. The lists are the same for everyone: kept a while."""
    calls = []

    def answer(url, timeout):
        calls.append(url)
        return {"data": [{"definition": {"name": "Aid"}}]}

    monkeypatch.setattr(ddb, "_get_json", answer)
    monkeypatch.setattr(ddb, "_lists", {})
    url = ddb.CLASS_SPELLS_URLS[0].format(class_id=7, level=3)
    assert ddb._spell_list(url, 5) == ddb._spell_list(url, 5) == [{"definition": {"name": "Aid"}}]
    assert len(calls) == 1
    monkeypatch.setattr(ddb.time, "time", lambda: 9e12)  # hours later: read again
    ddb._spell_list(url, 5)
    assert len(calls) == 2


def test_of_a_spells_two_copies_the_2024_one_is_offered(monkeypatch):
    """Nov 2, the live test: D&D Beyond lists Detect Evil and Good twice for a Cleric, the 2014 copy first. Keeping the
    first and offering only 2024 spells left a dropped Detect Evil and Good with nothing to prepare it again with."""
    old = {"definition": {"id": 1, "name": "Detect Evil and Good", "level": 1, "sources": [{"sourceId": 1}]}}
    new = {"definition": {"id": 2, "name": "Detect Evil and Good", "level": 1, "sources": [{"sourceId": 145}]}}
    monkeypatch.setattr(ddb, "fetch_character_json", lambda ddb_id, timeout: {
        "classes": [{"level": 9, "definition": {"id": 2, "canCastSpells": True}}]})
    monkeypatch.setattr(ddb, "_spell_list", lambda url, timeout: [old, new] if "always-known" in url else [])
    got = ddb.fetch_character("1")["askdnd"]["availableSpells"]["2"]
    assert [s["definition"]["id"] for s in got] == [2]


def test_an_item_of_several_charges_is_gone_once_all_are_used():
    """Issue 162: a Soul Coin (3 of 3, used up) said 'gone once used', as if one use ended it."""
    from app.ddb_sheet import _Sheet

    sheet = _Sheet.__new__(_Sheet)
    sheet.pb, sheet.mods = 3, {}
    three = sheet.limited_use({"maxUses": 3, "numberUsed": 0, "resetType": "Consumable"})
    one = sheet.limited_use({"maxUses": 1, "numberUsed": 0, "resetType": "Consumable"})
    assert three["reset_phrase"] == "gone once all are used" and one["reset_phrase"] == "gone once used"
