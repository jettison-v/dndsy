"""An Undo gives back only what D&D Beyond got (issue 486): a potion, a spell's slot, a class feature's points and their
healing, each undone before it went, on its way, after it landed, and after it failed."""
import copy
import json
from pathlib import Path
from urllib.parse import quote

import pytest
from sqlalchemy import select

from app import characters, ddb_bridge, resources
from app.models import BridgeBatch, BridgeIntent
from tests.table_setup import char
from tests.test_ddb_bridge import make, sheet_read
from tests.test_item_use import hurt

FIXTURES = Path(__file__).parent / "fixtures" / "ddb"


def potion(db, sheet):
    cole, pid = hurt(db, sheet)
    return cole, f"/characters/{cole.id}/use/{pid}", {}


def cast(db, sheet):
    cole = char(db, "Cole")
    return cole, f"/characters/{cole.id}/cast?key={quote('spell:Cure Wounds')}", {"way": "slot:1"}


def free_cast(db, sheet):
    cole = big_c(db, sheet)
    return cole, f"/characters/{cole.id}/cast?key={quote('spell:Hellish Rebuke')}", {"way": "free"}


def lay_on_hands(db, sheet):
    cole = big_c(db, sheet)
    return cole, f"/characters/{cole.id}/feature?key={quote('action:Lay On Hands: Heal')}", {"way": "heal", "n": "7", "target": str(cole.id)}


def counter(db, sheet):
    cole = big_c(db, sheet)
    pool = next(f for f in ddb_bridge.fields(ddb_bridge.numbers(cole)) if f.startswith("uses:") and (resources.count(resources._sheet(db, cole), f) or {}).get("left"))
    return cole, f"/characters/{cole.id}/count?field={quote(pool)}", {"to": "use"}


def item_count(db, sheet):
    cole, pid = hurt(db, sheet)
    return cole, f"/characters/{cole.id}/count?field=item:{pid}", {"to": "use"}


def inspiration(db, sheet):
    cole = big_c(db, sheet)
    return cole, f"/characters/{cole.id}/inspiration", {"to": "spend" if ddb_bridge.fields(ddb_bridge.numbers(cole))["inspiration"] else "gain"}


def big_c(db, sheet):
    sheet.clear()
    sheet.update(copy.deepcopy(json.loads((FIXTURES / "big_c.json").read_text())["data"]))
    sheet["removedHitPoints"] = 7
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    return cole


def rounds(db, cole, sheet):
    """Everything waiting is made, until nothing is."""
    for _ in range(6):
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
        if not (batch := ddb_bridge.outbox(db, cole)):
            break
        make(sheet, batch)
        ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
        db.commit()
    db.commit()


@pytest.mark.parametrize("what", [potion, cast, free_cast, lay_on_hands, counter, item_count, inspiration])
@pytest.mark.parametrize("when", ["not gone", "failed", "on its way, then lands", "on its way, then fails", "landed"])
def test_an_undo_gives_back_only_what_went(player, db, sheet, what, when):
    """The weekly review (issue 486): a potion drunk whose change failed gave one back when undone, and D&D Beyond ended
    with a potion more than there was; the same with a slot, and with a class feature's points."""
    cole, url, form = what(db, sheet)
    db.commit()
    before = ddb_bridge.fields(ddb_bridge.numbers(cole))
    used = player.post(url, data=form)
    assert used.status_code == 200, used.text
    used, batch = used.json(), None
    if when != "not gone":
        batch = ddb_bridge.outbox(db, cole)
        assert batch
        db.commit()

    def lands():
        make(sheet, batch)
        ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
        db.commit()

    def fails():
        db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
        ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
        db.commit()
    if when == "landed":
        lands()
        db.refresh(cole)
        assert ddb_bridge.fields(ddb_bridge.numbers(cole)) != before
    elif when == "failed":
        fails()
    r = player.post(used["undoUrl"], data=used["undo"])
    assert r.status_code == 200, r.text
    db.expire_all()
    if when.endswith("lands"):
        lands()
    elif when.endswith("fails"):
        fails()
    rounds(db, cole, sheet)
    db.expire_all()
    after = ddb_bridge.fields(ddb_bridge.numbers(cole))
    assert {f: v for f, v in after.items() if before.get(f) != v} == {}
    assert not [i.label for i in db.scalars(select(BridgeIntent)) if i.state not in ("live", "dismissed")]
    assert player.post(used["undoUrl"], data=used["undo"]).status_code == 409  # (once)
