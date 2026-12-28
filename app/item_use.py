"""Using an item in play (the rest of roadmap step 5; Brett, 2026-10-30, docs/mockups/potions-and-charges.html).

A column on Battle has an Items section that follows pinning, the rest in the side panel (character_views.battle_columns).
An item's button opens a small window like a roll (app.js "using an item"), and using it makes the change on D&D Beyond
through the bridge, only while the sheet can be reached:

- **What one use changes** (conditions.item_spends): an item's count or its charges, as D&D Beyond counts them.
- **Healing** rolls in Table rolls for all to see. Drink heals you at once: there's no ruling to make. Give spends the
  giver's potion and leaves Apply to on the roll, like any other healing roll.
- **An effect** (conditions.on_use: a Potion of Water Breathing) starts when it's used.
- **Undo** on the corner card takes it back, except a heal that brought someone up from 0: that also ended Unconscious
  and cleared the death save marks, so it's undone by hand.

Nothing here decides what an item does beyond its numbers: other effects are the table's to play out.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app import character_views as views
from app import characters as chars
from app import conditions as cond
from app import ddb_bridge, ddb_sheet, heals, hit_points, house_rules, live, picks, realtime, table_rolls, web
from app.auth import current_user, is_dm
from app.db import get_db
from app.models import Character, TableRoll
from app.templating import templates

router = APIRouter()


def _guard(db: Session, request: Request, character_id: int) -> tuple[Character, dict]:
    user, ch = current_user(request), db.get(Character, character_id)
    if not user or not ch or not picks.can_edit(db, user, ch) or not ddb_bridge.on_for(db, ch):
        raise HTTPException(404)
    return ch, user


def _sheet(db: Session, ch: Character) -> dict:
    sheet = views.apply_overrides(ddb_bridge.as_shown(db, ch, chars.character_summary(ch)) or {}, house_rules.sheet_overrides(db, ch.campaign_id)) or {}
    return {**sheet, "_item_choices": ch.item_choices}


def _item(db: Session, ch: Character, item_id: int) -> tuple[dict, dict]:
    """The item and its option on Battle, as shown: with what's on its way."""
    sheet, key = _sheet(db, ch), f"item:{item_id}"
    it = next((x for x in sheet.get("inventory") or [] if x["key"] == key), None)
    o = next((x for x in views.options(sheet, set()) if x["key"] == key and x.get("use")), None) if it else None
    if not o:
        raise HTTPException(404)
    return it, o


def _others(db: Session, ch: Character) -> list[str]:
    """Who a potion can go to: the rest of the table."""
    return [r["name"] for r in live.rows_from(db) if r["id"] != ch.id]


def _spend(db: Session, ch: Character, it: dict, how: str, back: bool = False, n: int = 1, change: int = 0) -> int | None:
    """One used, or `back` again (for the `change` that took it): the change's id."""
    item_id = int(it["key"].split(":", 1)[1])
    label = f"{ch.name}: {it['name']}" + (" put back" if back else " used") + (f" ({n} charges)" if n > 1 else "")
    if how == "charges":  # (a wand's spell can take several: Wand of Fireballs at a higher level)
        most = ddb_sheet.most(ch.snapshot.raw, "charges", item_id)
        made = "use", {"field": f"charges:{item_id}", "delta": -n if back else n, "max": most}
    else:
        made = "item", {"item": item_id, "delta": 1 if back else -1, "name": it["name"]}
    return ddb_bridge.give_back(db, ch, change, *made, label) if back else ddb_bridge.add(db, ch, *made, label)


def _start(db: Session, ch: Character, it: dict, ou: dict) -> None:
    name = ou["starts"]
    if any(c.get("name") == name for c in cond.shown(ch.conditions, _sheet(db, ch).get("conditions"), True)):
        return
    if name in cond.ON_DDB:
        ddb_bridge.add(db, ch, "set", {"field": cond.ddb_field(name), "value": True}, f"{ch.name}: {name} ({it['name']})")
    ch.conditions = cond.add(ch.conditions, name, it["name"], ou.get("note", ""))


def _end(db: Session, ch: Character, name: str) -> None:
    if name in cond.ON_DDB:
        ddb_bridge.add(db, ch, "set", {"field": cond.ddb_field(name), "value": False}, f"{ch.name}: no longer {name}")
    ch.conditions = cond.end(ch.conditions, name) or None


@router.get("/characters/{character_id:int}/use/{item_id:int}")
def window(request: Request, character_id: int, item_id: int, db: Session = Depends(get_db)):
    """What the item's button opens, in the roll window."""
    ch, _ = _guard(db, request, character_id)
    it, o = _item(db, ch, item_id)
    return templates.TemplateResponse(request, "_use_window.html", {"c": ch, "it": it, "o": o, "others": _others(db, ch) if o["use"]["gives"] else [],
                                                                    "reachable": ddb_bridge.reachable(ch), "starts": (cond.on_use(it) or {}).get("starts", ""),
                                                                    "roll": views.item_roll(o, _sheet(db, ch)), "drinks": _drinks(o)})


def _drinks(o: dict) -> dict | None:
    """A potion's healing (one you drink or give): rolled here as it's used, from its own roll's plan; any other item's
    roll is the roll card's, opened by Use and roll."""
    r = views.item_roll(o)
    return r if r and o["use"]["gives"] and r["kind"] == "heal" else None


@router.post("/characters/{character_id:int}/use/{item_id:int}")
def use(request: Request, character_id: int, item_id: int, to: str = Form(""), bead: str = Form(""), db: Session = Depends(get_db)):
    """Use one: the window's Drink, Read or Use, or Give (`to`: who, for the table to read)."""
    ch, user = _guard(db, request, character_id)
    ddb_bridge.reach(ch)
    it, o = _item(db, ch, item_id)
    if not o["use"]["left"]:
        gone = "gone once used" if (o["use"].get("max") or 1) == 1 else "gone once all are used"  # (issue 162)
        raise HTTPException(409, f"{it['name']}: none left, {o['use']['back'] or gone}.")
    if not o["use"]["gives"] or (to and to not in _others(db, ch)):
        to = ""
    me = picks.user_row(db, user)
    how = cond.item_spends(it)
    beads = ((o.get("recipe") or {}).get("use") or {}).get("beads") or ((o.get("recipe") or {}).get("use") or {}).get("spells") or []
    pick = beads[int(bead)] if bead.isdigit() and int(bead) < len(beads) else None
    n = int((pick or {}).get("charges") or 1) if how == "charges" else 1
    if n > (o["use"]["left"] or 0):
        raise HTTPException(409, f"{it['name']}: {n} charges, and {o['use']['left']} left.")
    took = _spend(db, ch, it, how, n=n)
    undo: dict | None = {"spent": how, "took": took, **({"n": str(n)} if n > 1 else {})}
    verb = {"Drink": "Drank", "Read": "Read", "Use": "Used"}[o["use"]["verb"]]
    text = f"Gave {to} {it['name']}" if to else f"{verb} {it['name']}"
    if pick:  # (a Necklace of Prayer Beads' bead, or a wand's or staff's spell)
        text += f": {pick['name']}" + (f", {pick['spell']}" if pick["spell"] != pick["name"] else "")
    row = None
    if drink := _drinks(o):  # (its dice from the plan its Heal button carries: one roll, however it's made)
        given = next((r["id"] for r in live.rows_from(db) if to and r["name"] == to), None)  # (whom it's for: asked to apply it, app/heals.py)
        row = table_rolls.add_roll(db, ch, me.id, f"{it['name']} for {to}" if to else it["name"], drink["formula"], for_id=given)
    if row and not to:
        w = hit_points.working(db, ch, "heal", [{"amount": row.total, "type": ""}])
        said = hit_points.make(db, ch, user, row, "heal", w)
        text += f": {said}"
        undo = None if w["up"] else {**undo, "heal": w["hp_after"] - w["hp_before"], "roll": row.id, "healed_by": w.get("change") or 0}
    elif row:
        text += f" ({row.total} on the roll, waiting for {to}'s player to apply it)"
        undo = {**undo, "roll": row.id}  # (Undo takes the healing back too: it stops waiting for them)
    if (ou := cond.on_use(it)):
        _start(db, ch, it, ou)
        text += f": {ou['starts']}"
        undo = undo and {**undo, "cond": ou["starts"]}
    db.commit()
    out = {"text": text, "undo": undo, "undoUrl": f"/characters/{ch.id}/use/{item_id}/undo", "deliver": web.deliver_now(ch)}
    if row:
        db.refresh(row)
        out |= table_rolls.reply_body(request, db, row, me.id, is_dm(user))
    return JSONResponse(out)


@router.post("/characters/{character_id:int}/items/{item_id:int}/kind")
def mark_kind(request: Request, character_id: int, item_id: int, kind: str = Form(""), db: Session = Depends(get_db)):
    """Which kind this copy of an item is, marked by its player (conditions.item_options). Kept on the character until
    askdnd has its own inventory (Brett, 2026-10-30)."""
    user, ch = current_user(request), db.get(Character, character_id)
    if not user or not ch or not picks.can_edit(db, user, ch):
        raise HTTPException(404)
    it = next((x for x in (chars.character_summary(ch) or {}).get("inventory") or [] if x["key"] == f"item:{item_id}"), None)
    kinds = cond.item_options(it) if it else None
    if not kinds or (kind and kind not in [c["name"] for c in kinds["choices"]]):
        raise HTTPException(404)
    ch.item_choices = {k: v for k, v in {**ch.item_choices, str(item_id): kind}.items() if v}
    db.commit()
    out = Response(status_code=204)
    out.headers["HX-Trigger"] = web.changed(ch, toast=f"{it['name']}: {kind}" if kind else f"{it['name']}: not marked")
    return out


@router.post("/characters/{character_id:int}/use/{item_id:int}/undo")
def undo_use(request: Request, character_id: int, item_id: int, spent: str = Form(""), heal: int = Form(0), roll: int = Form(0),
             cond_name: str = Form("", alias="cond"), n: int = Form(1), took: int = Form(0), healed_by: int = Form(0), db: Session = Depends(get_db)):
    """The corner card's Undo: the same changes the other way (`n`: the charges a wand's spell took), each only if the
    change it reverses went (`took`, `healed_by`: their ids)."""
    ch, _ = _guard(db, request, character_id)
    ddb_bridge.reach(ch)
    it = next((x for x in _sheet(db, ch).get("inventory") or [] if x["key"] == f"item:{item_id}"), None)
    if not it or spent not in ("charges", "item"):
        raise HTTPException(404)
    _spend(db, ch, it, spent, back=True, n=max(1, min(n, 10)) if spent == "charges" else 1, change=took)
    if heal > 0:
        ddb_bridge.give_back(db, ch, healed_by, "hp", {"amount": -heal, "undo": True}, f"{ch.name}: {it['name']} undone")
    if cond_name in cond.KNOWN:
        _end(db, ch, cond_name)
    r = db.get(TableRoll, roll) if roll else None
    if r and r.character_id == ch.id and (done := hit_points.applied(db, r).get(ch.id)):
        done.label, done.total = f"Undone: {done.label}"[:120], 0
        realtime.announce(db, ch.campaign_id, "rolls")
    elif r and r.character_id == ch.id and heals.for_of(r) and not hit_points.applied(db, r):  # (given, not applied yet)
        r.label, r.total = f"Undone: {r.label}"[:120], 0
        realtime.announce(db, ch.campaign_id, "rolls")
    db.commit()
    return JSONResponse({"text": f"{it['name']} put back", "deliver": web.deliver_now(ch)})
