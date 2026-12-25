"""Backstage › Campaigns (admins, /manage/campaigns): every campaign, creating one, and moving characters between them
(data organization step 4). And each campaign's Backstage › Settings (/c/<campaign>/manage/settings): its name, the
DM's name and its D&D Beyond campaign id, which its DM can change too (Manage layout, 2026-10-23), its books
(app/books.py: which private rules books its lookups use; its DM and admins switch each on or off) and its VTT switch
(app/vtt.py: admins make a campaign a test one; its DM and admins switch finished pieces on). Who plays in a
campaign, and adding characters to it, are on its Backstage › Table (app/manage_table.py)."""

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import access, books, drawing, picture_window, review, trophies, vtt, web
from app import characters as chars
from app.auth import can_edit_settings, is_admin
from app.db import get_db
from app.models import Campaign, CampaignMember, Character, Role, User
from app.templating import templates

router = APIRouter()
DENIED = "Campaigns are set up by admins."
SETTINGS_DENIED = "A campaign's settings are for its DM and admins."
BACK = "/manage/campaigns"


def slug_for(db: Session, name: str) -> str:
    """A short address for the campaign ("Curse of Strahd" -> "curse-of-strahd"), unique."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "campaign"
    slug, n = base, 2
    while db.scalar(select(Campaign.id).where(Campaign.slug == slug)):
        slug, n = f"{base}-{n}", n + 1
    return slug


def overview(db: Session) -> dict:
    campaigns = list(db.scalars(select(Campaign).order_by(Campaign.id)))
    dms: dict[int, list[str]] = {}
    people = dict(db.execute(select(CampaignMember.campaign_id, func.count()).where(CampaignMember.left_on.is_(None))
                             .group_by(CampaignMember.campaign_id)).all())
    for m, u in db.execute(select(CampaignMember, User).join(User).where(CampaignMember.left_on.is_(None), CampaignMember.role == Role.DM)):
        dms.setdefault(m.campaign_id, []).append(u.name)
    everyone = list(db.scalars(select(Character).order_by(Character.name)))
    by_ddb = {c.ddb_campaign_id: c for c in campaigns if c.ddb_campaign_id}
    seen = chars.ddb_campaigns(db)
    rows = []
    for ch in everyone:
        here = next((c for c in campaigns if c.id == ch.campaign_id), None)
        # D&D Beyond says it's in another campaign: offer the matching askdnd campaign (never moved automatically)
        theirs = None if ch.copy_of_id else ch.ddb_campaign_id  # a test copy shares its original's D&D Beyond campaign
        mismatch = bool(theirs and here and here.ddb_campaign_id and theirs != here.ddb_campaign_id) or bool(theirs and not here)
        rows.append({"c": ch, "here": here, "mismatch": mismatch, "ddb_name": seen.get(theirs or "", ""),
                     "suggest": by_ddb.get(theirs) if mismatch else None})
    return {"campaigns": [{"c": c, "dms": dms.get(c.id, []), "people": people.get(c.id, 0),
                           "characters": [r["c"] for r in rows if r["here"] is c], "ddb_name": seen.get(c.ddb_campaign_id or "", "")}
                          for c in campaigns],
            "characters": rows,
            "unmatched": [(i, n) for i, n in seen.items() if i not in by_ddb]}


@router.get(BACK)
def page(request: Request, db: Session = Depends(get_db)):
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    return templates.TemplateResponse(request, "manage_campaigns.html", {**overview(db), "toast": request.session.pop("toast", None)})


@router.get(BACK + "/new")
def new_window(request: Request, db: Session = Depends(get_db)):
    """+ New campaign's small window (The Three Menus, part 5): a name, the DM's, its D&D Beyond campaign, test or not."""
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    return templates.TemplateResponse(request, "_new_campaign.html", {"unmatched": overview(db)["unmatched"]})


def ddb_id_from(text: str) -> str | None:
    """A D&D Beyond campaign as typed (issue 172): its id, or its link (dndbeyond.com/campaigns/1234567, with or
    without more after it); "" for none, None for what isn't either."""
    text = (text or "").strip()
    if not text:
        return ""
    m = re.search(r"dndbeyond\.com/campaigns/(\d+)", text) or re.fullmatch(r"(\d{1,20})", text)
    return m.group(1) if m else None


@router.post(BACK)
def create(request: Request, name: str = Form(""), dm_name: str = Form(""), ddb_campaign_id: str = Form(""),
           is_test: str = Form(""), db: Session = Depends(get_db)):
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    name = " ".join(name.split())[:200]
    if not name:
        request.session["toast"] = web.notice("Give the campaign a name.", "warn")
        return RedirectResponse(BACK, status_code=303)
    ddb = ddb_id_from(ddb_campaign_id)
    if ddb is None:
        request.session["toast"] = web.notice("That isn't a D&D Beyond campaign link or id: paste the address of its campaign page.", "warn")
        return RedirectResponse(BACK, status_code=303)
    c = Campaign(name=name, slug=slug_for(db, name), dm_name=" ".join(dm_name.split())[:200],
                 ddb_campaign_id=ddb or None, is_test=bool(is_test))
    db.add(c)
    db.commit()
    access.invalidate()
    request.session["toast"] = f"Created {name}. Add its people and characters on its Table."
    return RedirectResponse(f"/c/{c.slug}/manage/table", status_code=303)


SETTINGS_TABS = (("campaign", "Campaign"), ("books", "Books"), ("pictures", "Pictures"), ("features", "Features"))  # (SE1, Nov 25)


@router.get("/manage/settings")
def settings_page(request: Request, tab: str = "", db: Session = Depends(get_db)):
    user, denied = web.require(request, can_edit_settings, SETTINGS_DENIED)
    if denied:
        return denied
    campaign = web.campaign(db)
    if campaign is None:
        return web.not_found(request, "Pick a campaign first.")
    return templates.TemplateResponse(request, "manage_settings.html", {
        "campaign": campaign, "ddb_name": chars.ddb_campaigns(db).get(campaign.ddb_campaign_id or "", ""),
        "book_rows": books.rows(db, campaign), "vtt_rows": vtt.rows(campaign), "can_set_test": is_admin(user), "toast": request.session.pop("toast", None),
        "art": drawing.style(campaign), "art_choices": picture_window.style_choices(db, campaign), "art_refs": drawing.REFS,
        "trophy_mode": trophies.mode(campaign), "trophy_modes": trophies.MODES,
        "tabs": SETTINGS_TABS, "tab": tab if tab in dict(SETTINGS_TABS) else "campaign"})


@router.post("/manage/settings")
def save_settings(request: Request, name: str = Form(""), dm_name: str = Form(""), ddb_campaign_id: str = Form(""),
                  db: Session = Depends(get_db)):
    """The campaign in the address: its DM or an admin. Its address (/c/<slug>) stays the same."""
    user, denied = web.require(request, can_edit_settings, SETTINGS_DENIED)
    if denied:
        return denied
    c = web.campaign(db)
    ddb = ddb_id_from(ddb_campaign_id)
    if c is not None and ddb is None:
        request.session["toast"] = web.notice("That isn't a D&D Beyond campaign link or id: paste the address of its campaign page.", "warn")
    elif c is not None and " ".join(name.split()):
        c.name = " ".join(name.split())[:200]
        review.settle_asks(db, c.id)
        c.dm_name = " ".join(dm_name.split())[:200]
        c.ddb_campaign_id = ddb or None
        db.commit()
        access.invalidate()
        request.session["toast"] = "Saved"
    elif c is not None:
        request.session["toast"] = web.notice("Give the campaign a name.", "warn")
    return RedirectResponse(f"{web.base(c)}/manage/settings", status_code=303)


@router.post("/manage/settings/test")
def set_test(request: Request, is_test: str = Form(""), db: Session = Depends(get_db)):
    """Mark the campaign in the address as a test campaign (it holds test data: test copies of characters), or not. Admins only."""
    user, denied = web.require(request, is_admin, "Only admins make a campaign a test one.")
    if denied:
        return denied
    c = web.campaign(db)
    toast = ""
    if c is not None:
        c.is_test = bool(is_test)
        db.commit()
        access.invalidate()
        toast = f"{c.name} is {'a test campaign: test copies of characters can be added on Backstage › Table' if c.is_test else 'no longer a test campaign'}."
    return web.switched(request, toast, f"{web.base(c)}/manage/settings?tab=campaign#test")


@router.post("/manage/settings/vtt/{key}")
def switch_piece(request: Request, key: str, on: str = Form(""), db: Session = Depends(get_db)):
    """Switch a feature, or Labs, on or off for this campaign's table (app/vtt.py): its DM or an admin."""
    user, denied = web.require(request, can_edit_settings, SETTINGS_DENIED)
    if denied:
        return denied
    c = web.campaign(db)
    toast = ""
    if c is not None:
        toast = vtt.switch(c, key, bool(on))
        db.commit()
        access.invalidate()
    f = vtt.feature(key)
    return web.switched(request, toast, f"{web.base(c)}/manage/settings?tab=features#{'labs' if key == vtt.LABS or (f and f.labs) else 'features'}",
                        reload=key == vtt.LABS)  # (Labs on shows its features, off hides them)


@router.post("/manage/settings/books/{key}")
def switch_book(request: Request, key: str, on: str = Form(""), db: Session = Depends(get_db)):
    """Switch one of askdnd's books on or off for this campaign's lookups: its DM or an admin. Checked once: every
    lookup reads the campaign's list (app/books.py)."""
    user, denied = web.require(request, can_edit_settings, SETTINGS_DENIED)
    if denied:
        return denied
    c = web.campaign(db)
    toast = ""
    if c is not None:
        toast = books.switch(c, key, bool(on))
        db.commit()
    return web.switched(request, toast, f"{web.base(c)}/manage/settings?tab=books#books")


@router.post(BACK + "/characters/{character_id:int}/move")
def move(request: Request, character_id: int, campaign_id: str = Form(""), back: str = Form(""), db: Session = Depends(get_db)):
    """Move a character: its time in the old campaign ends today and stays in that campaign's story. `back`: from a
    campaign's Table, which it returns to."""
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    ch = db.get(Character, character_id)
    target = db.get(Campaign, int(campaign_id)) if campaign_id.isdigit() else None
    if ch is not None:
        for there in {ch.campaign_id, target.id if target else None} - {None}:
            review.settle_asks(db, there)
        chars.move(db, ch, target.id if target else None)
        db.commit()
        request.session["toast"] = f"{ch.name} is now in {target.name}" if target else f"{ch.name} is in no campaign now"
    return RedirectResponse(back if back.startswith("/c/") and back.endswith("/manage/table") else BACK, status_code=303)
