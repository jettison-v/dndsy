"""Pictures in askdnd (Brett, 2026-11-04, docs/mockups/pictures/: one Picture window wherever a picture goes, one kind
of picture, one place): a World entry's (a person, place, faction, map) and one of a character's creatures' (a familiar
keeps one picture across its forms). Added in the one window (app/picture_window.py) by uploading, drawing from a
description (app/drawing.py) or taking D&D Beyond's art (a link, never copied). Uploads and drawings are checked,
resized and re-encoded with Pillow (which also strips camera metadata such as GPS), then kept in file storage
(app/files.py): up to 1200 px plus a square thumbnail. Whoever can change the thing can change its picture: the DM,
reviewers and admins for the World; a creature's master's player and the DM. Player characters keep their D&D Beyond
portrait.
"""

import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from app import access, files
from app.models import CampaignCharacter, Character, Entity, EntityPicture, EntityRelation, Status

MAX_UPLOAD = 15 * 1024 * 1024
FULL_SIZE, THUMB_SIZE = 1200, 320
ZOOM_MAX = 3.0  # (Frame it: up to three times in)
Image.MAX_IMAGE_PIXELS = 60_000_000  # bigger than any phone photo; refuses "decompression bombs"


class PictureError(Exception):
    pass


# What a picture is of decides how it's drawn and cut (Brett, 2026-11-04: "a weapon (showing the whole item) or a profile
# image (just showing the head)"): the framing added to a description, OpenAI's size for it, and where the square version
# is cut (faces sit high; anything else in the middle). One rule for every place a picture shows.
FRAMES = {
    "portrait": (("A head-and-shoulders portrait: the whole head and shoulders in frame, the face in the upper middle, "
                 "looking toward the viewer."), "1024x1024", (0.5, 0.35)),
    "creature": ("The whole creature, centred, seen from a little above eye level, nothing cut off.", "1024x1024", (0.5, 0.45)),
    "item": ("The whole object, centred and complete with nothing cut off, on a plain background, evenly lit.", "1024x1024", (0.5, 0.5)),
    "place": ("A wide view of the place at eye level, as a traveller first sees it; no people up close.", "1536x1024", (0.5, 0.5)),
    "faction": ("The group's emblem or banner, centred on a plain background.", "1024x1024", (0.5, 0.5)),
    "scene": ("A wide scene that shows what happens, with room around it.", "1536x1024", (0.5, 0.5)),
    "cover": ("A book's cover, upright.", "1024x1536", (0.5, 0.4)),  # (a rule book's: uploaded only, never drawn, issue 117; its size is the
    # drawing service's nearest upright one, unused: a cover is shown whole in D&D Beyond's 250 × 327, app.css .book-cover, issue 196)
}
KIND_FRAMES = {"pc": "portrait", "npc": "portrait", "creature": "creature", "item": "item", "place": "place", "faction": "faction",
               "quest": "scene", "other": "scene"}


def can_manage(user: dict | None) -> bool:
    """The DM runs the story, so the DM adds pictures; so can reviewers and admins."""
    return bool(user) and access.allows("story_extras", access.level(user.get("email")), access.role(user.get("email")))


def process(raw: bytes, centering: tuple[float, float] = (0.5, 0.35)) -> tuple[bytes, bytes]:
    """(full, thumb) as WebP, or PictureError with a message for the person uploading."""
    if not raw:
        raise PictureError("Choose a picture first.")
    if len(raw) > MAX_UPLOAD:
        raise PictureError("That picture is over 15 MB. Try a smaller one.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(raw))
            img.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, SyntaxError):
        raise PictureError("That file isn't a picture askdnd can read (JPEG, PNG, WebP or GIF work).") from None
    img = ImageOps.exif_transpose(img)  # phone photos come sideways otherwise
    img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
    full = img.copy()
    full.thumbnail((FULL_SIZE, FULL_SIZE))
    thumb = ImageOps.fit(img, (THUMB_SIZE, THUMB_SIZE), centering=centering)  # (FRAMES: faces sit high in portraits)

    def webp(im: Image.Image) -> bytes:
        out = io.BytesIO()
        im.save(out, "WEBP", quality=82, method=4)
        return out.getvalue()

    return webp(full), webp(thumb)


@dataclass
class Owner:
    """What a picture belongs to, as the Picture window names it (`ref`): "entity:<id>", "creature:<character>:<id>" or
    "book:<key>" (a rule book's cover)."""
    ref: str
    campaign_id: int | None
    name: str  # "Pip's picture"
    words: str  # what Describe it starts from
    ddb_art: str = ""  # D&D Beyond's art for it, if it has some
    entity: Entity | None = None
    character: Character | None = None
    creature: str | None = None  # "familiar", or a creature's D&D Beyond id
    frame: str = "scene"  # what it's a picture of (FRAMES)
    book: str | None = None  # a rule book's key: its cover (issue 117), uploaded only, never drawn, seen only by admins
    draws: bool = True  # (Describe it offered: not for a book's cover, which is its publisher's art)

    @property
    def framing(self) -> str:
        return FRAMES[self.frame][0]

    @property
    def size(self) -> str:
        return FRAMES[self.frame][1]

    @property
    def centering(self) -> tuple[float, float]:
        return FRAMES[self.frame][2]


def _plays(db: Session, e: Entity, user: dict | None) -> bool:
    """Is this the World entry of a character this person plays? (Its picture is theirs to change, Brett Nov 9.)"""
    from app import characters as chars
    from app import picks
    from app.models import EntityKind

    if not user or e.kind != EntityKind.PC:
        return False
    ch = chars.for_entity(db, e.id)
    return ch is not None and picks.can_edit(db, user, ch)


def owner(db: Session, ref: str, user: dict | None) -> Owner | None:
    """The thing `ref` names, if it exists and this person may change its picture; else None."""
    from app import characters as chars
    from app import creatures, hit_points

    kind, _, rest = (ref or "").partition(":")
    if kind == "entity" and rest.isdigit():
        e = db.get(Entity, int(rest))
        email = (user or {}).get("email")
        if e is None or (access.level(email) != access.ADMIN and access.current_campaign_id(email) != e.campaign_id):
            return None
        if not can_manage(user) and not _plays(db, e, user):  # (a player: their own character's entry, Brett Nov 9)
            return None
        from app.traits import traits_line

        who = f"{e.name} ({traits_line(e, ' ')})" if traits_line(e) else e.name  # (race and class first: Brett, Nov 7)
        return Owner(ref, e.campaign_id, e.name, (f"{who}: {e.summary}" if e.summary else who)[:600], entity=e,
                     frame=KIND_FRAMES.get(str(e.kind), "scene"))
    if kind == "creature":
        cid, _, crid = rest.partition(":")
        ch = db.get(Character, int(cid)) if cid.isdigit() else None
        if ch is None or not hit_points.can_apply(db, user, ch):
            return None
        sheet = chars.character_summary(ch)
        c = creatures.find(sheet, crid, ch)  # (askdnd's own too, as Battle lists them: issue 386)
        if c is None or not sheet:  # (no copy of its sheet, no card to draw it from: not there, never an error; issue 427)
            return None
        k = creatures.placed(ch, creatures.card(sheet, c), c)
        what = f"a {k['made'].lower()} {k['kind'].lower()}" if k["made"] else f"a {k['kind'].lower()}"
        return Owner(ref, ch.campaign_id, f"{k['name']}'s picture", f"{k['name']}, {ch.name}'s {k['role']}: {what}",
                     ddb_art=c.get("picture") or "", character=ch, creature=creature_key(c), frame="creature")
    if kind == "book":  # (a rule book's cover: admins only, as Rule books is; Brett's pick C1, issue 117)
        from app import books

        b = books.book(rest)
        if b is None or access.level((user or {}).get("email")) != access.ADMIN:
            return None
        return Owner(ref, None, f"{b.title}'s cover", b.title, book=b.key, frame="cover", draws=False)
    return None


def creature_key(c: dict) -> str:
    """A familiar keeps one picture across its forms; another creature has its own."""
    from app.creatures import FAMILIAR

    return "familiar" if c.get("group_id") == FAMILIAR else str(c["id"])


def find(db: Session, o: Owner) -> EntityPicture | None:
    if o.book is not None:
        return db.scalar(select(EntityPicture).where(EntityPicture.book == o.book))
    if o.entity is not None:
        return db.scalar(select(EntityPicture).where(EntityPicture.entity_id == o.entity.id))
    return db.scalar(select(EntityPicture).where(EntityPicture.character_id == o.character.id, EntityPicture.creature == o.creature))


def _row(db: Session, o: Owner, user: dict) -> EntityPicture:
    pic = find(db, o)
    if pic is None:
        pic = EntityPicture(entity_id=o.entity.id if o.entity is not None else None,
                            character_id=o.character.id if o.character is not None else None, creature=o.creature, book=o.book)
        db.add(pic)
    pic.added_by = (user.get("email") or "")[:320]
    return pic


def keep(db: Session, campaign_id: int | None, full: bytes, thumb: bytes) -> tuple[str, str]:
    """Both sizes into file storage: their keys."""
    try:
        return files.put(db, campaign_id, full, "image/webp"), files.put(db, campaign_id, thumb, "image/webp")
    except files.StorageNotReady:
        raise PictureError("askdnd can't keep pictures right now (its file storage isn't set up).") from None


def square(full: bytes, x: float, y: float, zoom: float) -> bytes:
    """The square version cut around a picture's middle (`x`, `y` as fractions) at `zoom`, as WebP: the Frame it step."""
    img = Image.open(io.BytesIO(full))
    img.load()
    w, h = img.size
    side = max(1, round(min(w, h) / max(1.0, zoom)))
    left = min(max(0, round(x * w - side / 2)), w - side)
    top = min(max(0, round(y * h - side / 2)), h - side)
    out = io.BytesIO()
    img.crop((left, top, left + side, top + side)).resize((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS).save(out, "WEBP", quality=82, method=4)
    return out.getvalue()


def frame(db: Session, o: Owner, x: float, y: float, zoom: float) -> EntityPicture:
    """Its middle and how far in, kept with the picture; the square version cut again around it. Only a picture askdnd
    keeps (D&D Beyond's art is a link: D&D Beyond frames it)."""
    pic = find(db, o)
    full = files.read(pic.file_key) if pic is not None and pic.file_key else None
    if full is None:
        raise PictureError("Only a picture askdnd keeps can be framed.")
    x, y = (min(1.0, max(0.0, float(v))) for v in (x, y))
    zoom = min(ZOOM_MAX, max(1.0, float(zoom)))
    thumb = square(full, x, y, zoom)
    try:
        pic.thumb_key = files.put(db, o.campaign_id, thumb, "image/webp")
    except files.StorageNotReady:
        raise PictureError("askdnd can't keep pictures right now (its file storage isn't set up).") from None
    pic.frame = {"x": round(x, 4), "y": round(y, 4), "zoom": round(zoom, 3)}
    return pic


def save(db: Session, o: Owner, raw: bytes, user: dict) -> EntityPicture:
    """An uploaded picture, checked and resized."""
    full, thumb = process(raw, o.centering)
    file_key, thumb_key = keep(db, o.campaign_id, full, thumb)
    pic = _row(db, o, user)
    pic.file_key, pic.thumb_key, pic.content_type, pic.source, pic.words, pic.style, pic.link = file_key, thumb_key, "image/webp", "upload", "", "", ""
    pic.frame = None
    return pic


def use_drawn(db: Session, o: Owner, file_key: str, thumb_key: str, words: str, style: str, user: dict) -> EntityPicture:
    """One of the pictures drawn from a description (already in file storage, app/drawing.py)."""
    pic = _row(db, o, user)
    pic.file_key, pic.thumb_key, pic.content_type, pic.source, pic.words, pic.style, pic.link = file_key, thumb_key, "image/webp", "drawn", words[:2000], style[:2000], ""
    pic.frame = None
    return pic


def use_link(db: Session, o: Owner, user: dict) -> EntityPicture:
    """D&D Beyond's art for it: shown from D&D Beyond, never copied."""
    if not o.ddb_art:
        raise PictureError("D&D Beyond has no art for this.")
    pic = _row(db, o, user)
    pic.file_key = pic.thumb_key = pic.frame = None
    pic.source, pic.link, pic.words, pic.style = "ddb", o.ddb_art[:500], "", ""
    return pic


def serve(db: Session, pic: EntityPicture, size: str = "full"):
    """The picture (or its thumbnail) for a route that has checked who may see it. The database connection goes back
    before the download (files.serve `release`)."""
    if size == "thumb":
        return files.serve(pic.thumb_key, pic.content_type, release=db)
    return files.serve(pic.file_key, pic.content_type, release=db)


def remove(db: Session, o: Owner) -> None:
    pic = find(db, o)
    if pic:
        db.delete(pic)


def _urls(p: EntityPicture, base: str) -> dict:
    if p.source == "ddb" or not p.file_key:
        return {"thumb": p.link, "full": ddb_full(p.link), "uploaded": True, "source": "ddb"}
    # ?v= changes with the picture, so the browser keeps each copy for good (files.CACHE_FOREVER)
    f = p.frame or {}
    return {"thumb": f"{base}?size=thumb&v={files.version(p.thumb_key)}", "full": f"{base}?v={files.version(p.file_key)}",
            "uploaded": True, "source": p.source,
            # where a wide band shows it from (object-position): its middle, once framed
            "pos": f"{f['x'] * 100:.1f}% {f['y'] * 100:.1f}%" if f else ""}


def creature_urls(db: Session, character_ids) -> dict[tuple[int, str], dict]:
    """{(character id, creature key): {"thumb", "full", "source"}} for the characters' creatures that have a picture."""
    ids = set(character_ids)
    if not ids:
        return {}
    return {(p.character_id, p.creature): _urls(p, f"/characters/{p.character_id}/creatures/{p.creature}/picture")
            for p in db.scalars(select(EntityPicture).where(EntityPicture.character_id.in_(ids)))}


def book_covers(db: Session) -> dict[str, dict]:
    """{book key: {"thumb", "full", …}} for the rule books with a cover (Rule books, admins only: their address is too)."""
    return {p.book: _urls(p, f"/manage/books/{p.book}/cover") for p in db.scalars(select(EntityPicture).where(EntityPicture.book.is_not(None)))}


def ddb_full(url: str) -> str:
    """D&D Beyond portrait URLs ask for a 150 px crop; without the query it's the original."""
    return url.split("?", 1)[0] if url else ""


def urls(db: Session, entity_ids) -> dict[int, dict]:
    """{entity_id: {"thumb", "full", "uploaded"}} for the entities that have a picture."""
    ids = set(entity_ids)
    if not ids:
        return {}
    out = {}
    for m in db.scalars(select(CampaignCharacter).where(CampaignCharacter.entity_id.in_(ids))):
        snap = m.character.snapshot
        portrait = ((snap.summary or {}) if snap else {}).get("portrait")
        if portrait:
            out[m.entity_id] = {"thumb": portrait, "full": ddb_full(portrait), "uploaded": False}
    pics = db.scalars(select(EntityPicture).where(EntityPicture.entity_id.in_(ids))
                      .options(load_only(EntityPicture.entity_id, EntityPicture.file_key, EntityPicture.thumb_key, EntityPicture.source, EntityPicture.link)))
    for p in pics:
        out[p.entity_id] = _urls(p, f"/campaign/{p.entity_id}/picture")
    return out


# ---------------------------------------------------------------- pictures to go by (feedback 34 and 36, Nov 7)
# Describe it can send other entries' pictures along with the words: a relative's, so a family looks related, and any
# entry named with @ that has one (the Leviathan, to draw Crow's Keep on its mast). Only what the person asking may see,
# only when ticked, and never the entry itself.
FAMILY = {"parent_of": ("Parent", "Child"), "sibling_of": ("Sibling", "Sibling")}  # (blood family: a spouse isn't)


def _sees(user: dict | None):
    return lambda e: e is not None and (e.status == Status.PUBLISHED or can_manage(user))


def relatives(db: Session, entity: Entity | None, user: dict | None) -> list[dict]:
    """The entry's parents, children and siblings that have a picture: [{"id", "name", "label"}] ("Parent", "Child")."""
    if entity is None:
        return []
    sees, out = _sees(user), {}
    for r in db.scalars(select(EntityRelation).where(EntityRelation.type.in_(FAMILY),
                                                     (EntityRelation.from_entity_id == entity.id) | (EntityRelation.to_entity_id == entity.id))):
        mine = r.from_entity_id == entity.id
        other = r.to_entity if mine else r.from_entity
        if other.id != entity.id and sees(other):  # (I'm the parent: they're my child; they're the parent: they're mine)
            out[other.id] = {"id": other.id, "name": other.name, "label": FAMILY[r.type][1 if mine else 0]}
    pics = urls(db, list(out))
    return sorted(({**x, "pic": pics[i]["thumb"]} for i, x in out.items() if i in pics), key=lambda x: x["name"].casefold())


def named(db: Session, o: Owner, name: str, user: dict | None) -> Entity | None:
    """The entry an @ name picked, if it has a picture this person may see and send (not the picture's own entry)."""
    if not o.campaign_id or not name.strip():
        return None
    key = name.strip().casefold()  # (the @ picker inserts an entry's own name; an alias works too)
    e = next((x for x in db.scalars(select(Entity).where(Entity.campaign_id == o.campaign_id))
              if x.name.casefold() == key or any(a.alias.casefold() == key for a in x.aliases)), None)
    if e is None or (o.entity is not None and e.id == o.entity.id) or not _sees(user)(e) or e.id not in urls(db, [e.id]):
        return None
    return e


def usable(db: Session, o: Owner, ids: list[int], user: dict | None) -> list[Entity]:
    """The ticked entries, as checked again here: this campaign's, seen by this person, with a picture."""
    sees = _sees(user)
    out = [e for e in (db.get(Entity, i) for i in dict.fromkeys(ids)) if e is not None and e.campaign_id == o.campaign_id
           and sees(e) and not (o.entity is not None and e.id == o.entity.id)]
    pics = urls(db, [e.id for e in out])
    return [e for e in out if e.id in pics]

