# The next bridge update: what D&D Beyond accepts (Roadmap item 19, step 100)

Recorded Nov 30 on the Mac Mini's test seats (Vi's seat on Trah (twin), Levi's seat on Big C (twin)), each change made
once through character-service with the seat's own sign-in, exactly as the bridge's `call` makes it, and put back. The
paths came from D&D Beyond's own sheet code (its `putCharacterLifeHpBonus`, `putCharacterFeatChoice`,
`postCharacterCustomItemV5` requests), the bodies from what that code sends. All three answered 200.

## Maximum hit points (Aid; step 102)

- `PUT /character/v5/life/hp/bonus` `{characterId, bonusHitPoints}`: the sheet's **Hit Point Max Modifier**. Its answer is
  `{miscHpBonus: 5}`; the character then reads `bonusHitPoints: 5`. `null` puts it back to none (Trah's twin had
  `null` before, `null` after).
- `PUT /character/v5/life/hp/override` `{characterId, overrideHitPoints}` is the sheet's Override; askdnd never sets it
  (it replaces the whole maximum).
- Aid raises the maximum *and* the current Hit Points by the same amount: the bonus does the maximum; the current Hit
  Points need nothing (D&D Beyond keeps damage taken, `removedHitPoints`, so current rises with the maximum). Ending Aid
  puts the bonus back to what it was, and current Hit Points above the new maximum come down with it.
- The bonus is one number shared with anything else the player put there: askdnd adds to and takes from it, never sets
  it outright, and remembers what Aid added.

## Weapon masteries (step 101)

- In 2024 sheets a weapon mastery isn't a class feature choice: the class feature grants the **Weapon Mastery feat**
  (feat 1789212), and each mastery is one of that feat's choices (`choices.feat`, type 3, the option a weapon). Big C
  has two, Trah's Fighter 1 none recorded on his twin.
- `PUT /character/v5/feat/choice` `{characterId, id: <feat id>, type: 3, choiceKey, choiceValue: <option id>}` answers
  "Feat choice successfully updated." and gives the sheet's `weapon-mastery` modifiers for the new weapon (one per
  version of it: Sap (Longsword), Sap (Longsword, Silver)…).
- **The choice's key changes each time it's set**: `3-261841` becomes `3-261841-128040501`, then `…-128040534`. askdnd
  reads the current key from the sheet just before each change and matches a choice by its first two parts.
- Setting it back to `null` doesn't clear a choice; there's always a weapon in each slot once chosen, so Undo sets the
  previous weapon back, never "none".
- Big C (twin) had no masteries chosen; it now holds the real Big C's (Sap with the longsword, Slow with the javelin).

## A custom item (giving a homebrew item; step 103)

- `POST /character/v5/custom/item` `{characterId, name, description, quantity, cost, weight, notes}` answers the new
  item `{id, name, description, weight, cost, quantity, notes}`; it shows in `customItems` and as an inventory row
  (its definition id is the custom item's id).
- `DELETE /character/v5/custom/item` `{characterId, id}` takes it off again (inventory row and all); Trah's twin is back
  to its 9 custom items.
- The item's words go in `description` (D&D Beyond shows them as HTML); askdnd's homebrew item plays for the character
  by its name, as the Beasty Bone does.

## For the extension (WRITES)

Four new requests join the bridge's allowed list (extension 0.14.0: 0.13.0 is the numbered fight reports), in `extension/askdnd-bridge/ddb-page.js` and `app/ddb_fields.py`
together: `PUT /character/v5/life/hp/bonus`, `PUT /character/v5/feat/choice`, `POST /character/v5/custom/item` and
`DELETE /character/v5/custom/item`. Only for the character the batch names, as every write; a feat choice only for the
Weapon Mastery feat.

The scripts are on the Mini (`~/askdnd-tests/r19_record.py`, `r19_mastery_put.py`, `r19_mastery_fix.py`), test only.
