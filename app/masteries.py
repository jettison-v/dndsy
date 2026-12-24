"""Weapon masteries changed from askdnd (Roadmap item 19, step 101; Brett's pick 2 on docs/mockups/choices-in-askdnd/:
"Change a mastery", Nov 25): the kinds of weapon whose mastery a character uses, the count its classes give, and one
changed at a time, after a Long Rest by the 2024 rules (said, never enforced: the DM rules).

D&D Beyond keeps each mastery as one of the Weapon Mastery feat's choices (recorded on the Mini, Nov 30:
docs/plans/2026-11-30-bridge-update-recorded.md); the change goes through the bridge as `mastery:<choice key>`
(app/ddb_fields.py, `PUT feat/choice`, extension 0.14.0), with Undo on the corner card. A slot D&D Beyond never filled
can be filled; none is ever emptied (D&D Beyond can't). The window is a Use window (app.js "using an item"), opened
from Sheet › Actions and from the Long Rest window."""

import copy
from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import class_rules, ddb_bridge, ddb_fields, web
from app.db import get_db
from app.item_use import _guard
from app.models import BridgeIntent, Character
from app.templating import templates

router = APIRouter()
CLASSES = ("Barbarian", "Fighter", "Paladin", "Ranger", "Rogue")  # (the 2024 classes with Weapon Mastery)


def _raw(ch: Character) -> dict:
    return (ch.snapshot.raw if ch.snapshot else None) or {}


def _now(db: Session, ch: Character) -> dict:
    """The sheet with every mastery change still on its way made (as ddb_bridge.as_shown shows the rest), so the window
    shows it and no weapon is had twice while one waits."""
    raw = copy.deepcopy(_raw(ch))
    for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == ch.id, BridgeIntent.kind == "set",
                                                    BridgeIntent.state.in_(ddb_bridge.OPEN)).order_by(BridgeIntent.id)):
        f = (it.data or {}).get("field") or ""
        if f.startswith("mastery:"):
            ddb_fields.put(raw, f, it.data.get("value"))
    return raw


def _definition(raw: dict) -> dict:
    """The choice definition the Weapon Mastery feat's choices draw their weapons from (its id is the choices'
    component type and type, "1088085227-3")."""
    rows = [r for r in ddb_fields.pick(raw, ["choices", "feat"]) or [] if isinstance(r, dict) and str(r.get("componentId")) == str(ddb_fields.WEAPON_MASTERY)]
    keys = {f"{r.get('componentTypeId')}-{r.get('type')}" for r in rows}
    return next((d for d in ddb_fields.pick(raw, ["choices", "choiceDefinitions"]) or [] if isinstance(d, dict) and d.get("id") in keys), {})


def _split(label: str) -> tuple[str, str]:
    """"Longsword (Sap)" -> ("Longsword", "Sap")."""
    weapon, _, rest = (label or "").partition(" (")
    return weapon.strip(), rest.rstrip(")").strip()


def slots(raw: dict) -> list[dict]:
    """Each mastery the character has, in D&D Beyond's order: {"key", "value", "weapon", "property"} (value None: not
    chosen on D&D Beyond yet)."""
    out = []
    for key in ddb_fields.masteries(raw):
        v = ddb_fields.value(raw, f"mastery:{key}")
        weapon, prop = _split(ddb_fields.option_label(raw, v)) if v else ("", "")
        out.append({"key": key, "value": v, "weapon": weapon, "property": prop})
    return out


def options(raw: dict) -> list[dict]:
    """Every weapon the feat's choices offer, by name: {"id", "weapon", "property"}. D&D Beyond's definition lists every
    weapon in every source; each choice names the ones it offers (`optionIds`: the books the campaign shares)."""
    rows = [r for r in ddb_fields.pick(raw, ["choices", "feat"]) or [] if isinstance(r, dict) and str(r.get("componentId")) == str(ddb_fields.WEAPON_MASTERY)]
    offered = {str(i) for r in rows for i in r.get("optionIds") or []}
    opts = [{"id": o.get("id"), **dict(zip(("weapon", "property"), _split(o.get("label") or "")))}
            for o in _definition(raw).get("options") or [] if isinstance(o, dict) and o.get("id") and (not offered or str(o["id"]) in offered)]
    return sorted(opts, key=lambda o: o["weapon"])


def rule(summary: dict, n: int) -> str:
    """"Paladin 6: masteries for 2 kinds of weapon. Change one after a Long Rest." """
    cls = [f"{c.get('name')} {c.get('level')}" for c in summary.get("classes") or [] if c.get("name") in CLASSES]
    kinds = f"{n} kind{'s' if n != 1 else ''} of weapon"
    return f"{' · '.join(cls) + ': ' if cls else ''}masteries for {kinds}. Change one after a Long Rest."


def shown(summary: dict | None) -> list[dict]:
    """What Sheet › Actions lists (askdnd's templates: `weapon_masteries`), from the summary, never the whole sheet
    (tests/test_page_speed.py): {"weapon", "property"}, one per kind of weapon."""
    return [{"weapon": w.title(), "property": p} for w, p in class_rules.masteries(summary or {}).items() if "," not in w]


@router.get("/characters/{character_id:int}/weapon-masteries")
def masteries_window(request: Request, character_id: int, db: Session = Depends(get_db)):
    """Change a mastery: from Sheet › Actions and the Long Rest window, in the Use window."""
    from app.characters import character_summary

    ch, _ = _guard(db, request, character_id)
    raw = _now(db, ch)
    have = slots(raw)
    if not have:  # (masteries D&D Beyond keeps another way than the Weapon Mastery feat's choices: said, not a blank window)
        return HTMLResponse(f'<button type="button" class="rp-x" aria-label="Close">×</button><div class="rw-title">Weapon masteries</div>'
                            f'<p class="use-said">{escape(ch.name)}\'s weapon masteries are kept another way on D&amp;D Beyond: change them there.</p>')
    chosen = {s["value"] for s in have if s["value"]}
    return templates.TemplateResponse(request, "_mastery_window.html", {
        "c": ch, "slots": have, "options": [o for o in options(raw) if o["id"] not in chosen],
        "rule": rule(character_summary(ch) or {}, len(have)), "reachable": ddb_bridge.reachable(ch)})


def _send(db: Session, ch: Character, raw: dict, key: str, value: int, label: str) -> str:
    ddb_bridge.add(db, ch, "set", {"field": f"mastery:{key}", "value": value}, f"{ch.name}: weapon mastery {label}")
    return label


@router.post("/characters/{character_id:int}/weapon-masteries")
def change(request: Request, character_id: int, slot: str = Form(""), weapon: str = Form(""), db: Session = Depends(get_db)):
    """One mastery changed to another weapon: on its way to D&D Beyond, with Undo."""
    ch, _ = _guard(db, request, character_id)
    ddb_bridge.reach(ch)
    raw = _now(db, ch)
    have = {s["key"]: s for s in slots(raw)}
    s = have.get(slot)
    if s is None:
        raise HTTPException(409, "Pick the mastery to change.")
    to = next((o for o in options(raw) if str(o["id"]) == weapon), None)
    if to is None:
        raise HTTPException(409, "Pick a weapon for it.")
    if any(x["value"] == to["id"] for x in have.values()):
        raise HTTPException(409, f"{ch.name} already has {to['weapon']}'s mastery.")
    was = f"{s['weapon']} ({s['property']})" if s["value"] else "a new one"
    said = _send(db, ch, raw, slot, to["id"], f"{was} → {to['weapon']} ({to['property']})")
    db.commit()
    out = {"text": f"{ch.name}: {said}, on its way to D&D Beyond", "deliver": web.deliver_now(ch)}
    if s["value"]:  # (a slot D&D Beyond never filled can't be emptied again: no Undo for it)
        undo = {"slot": slot, "back": str(s["value"]), "label": f"{to['weapon']} ({to['property']}) → {was}", "now": str(to["id"])}
        undo["sig"] = web.seal(undo, f"mastery-undo:{ch.id}")
        out |= {"undo": undo, "undoUrl": f"/characters/{ch.id}/weapon-masteries/undo"}
    return JSONResponse(out)


@router.post("/characters/{character_id:int}/weapon-masteries/undo")
def undo_change(request: Request, character_id: int, slot: str = Form(...), back: str = Form(...), label: str = Form(""), now: str = Form(""),
                sig: str = Form(""), db: Session = Depends(get_db)):
    """Put back exactly the mastery a change replaced, from what askdnd sealed."""
    ch, _ = _guard(db, request, character_id)
    if not web.sealed({"slot": slot, "back": back, "label": label, "now": now}, f"mastery-undo:{ch.id}", sig) or not back.isdigit():
        raise HTTPException(409, "That Undo isn't one askdnd gave.")
    ddb_bridge.reach(ch)
    raw = _now(db, ch)
    have = {s["key"]: s for s in slots(raw)}
    if slot not in have:
        raise HTTPException(409, "That mastery isn't on D&D Beyond any more.")
    if now and str(have[slot]["value"]) != now:  # (an older card's Undo never overwrites a later change: issue 278)
        raise HTTPException(409, "That mastery has changed again since: nothing to undo.")
    if any(k != slot and s["value"] == int(back) for k, s in have.items()):
        raise HTTPException(409, f"{ch.name} has that weapon's mastery in another place now.")
    said = _send(db, ch, raw, slot, int(back), label)
    db.commit()
    return JSONResponse({"text": f"{ch.name}: {said}, on its way to D&D Beyond", "deliver": web.deliver_now(ch)})
