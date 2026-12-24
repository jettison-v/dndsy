"""The fight, as heard from D&D Beyond's VTT (Brett, 2026-10-29: docs/mockups/turn-conditions.html; DECISIONS).

The table runs its fights in D&D Beyond's VTT, where the DM presses Next. askdnd only listens: the extension, on any
open VTT page (extension/askdnd-bridge/vtt-page.js; the DM's at least), passes on the order, the round and whose turn
it is whenever they change (`POST /bridge/fight/<game>`, app/ddb_bridge.py). It's kept on the campaign
(`Campaign.fight`) and every page there hears it (realtime.CAMPAIGN_SEES), where the **fight band** above the name on
every character page and on Party shows it (`_fight_band.html`).

- **Which campaign**: the one whose D&D Beyond campaign is that game (Backstage › Settings), else the ones whose own
  characters' sheets are in it (never a test copy's: it shares its original's game).
- **Who sees what**: everyone at the table sees the order, as D&D Beyond's VTT shows it; a token the DM hid is the
  DM's only.
- **When it's gone**: the fight ends when the VTT says so, and a fight not heard for `STALE` isn't shown (a VTT closed
  mid-fight leaves its last word behind).
"""

import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access, initiative
from app.models import Campaign, CampaignCharacter, Character

STALE = timedelta(hours=3)


def campaigns_for(db: Session, game_id: str) -> list[Campaign]:
    """The askdnd campaigns a D&D Beyond game is."""
    named = list(db.scalars(select(Campaign).where(Campaign.ddb_campaign_id == str(game_id))))
    if named:
        return named
    ids = db.scalars(select(CampaignCharacter.campaign_id).join(Character, Character.id == CampaignCharacter.character_id)
                     .where(Character.ddb_campaign_id == str(game_id), Character.copy_of_id.is_(None),
                            CampaignCharacter.left_on.is_(None)).distinct())
    return [db.get(Campaign, i) for i in ids]


def games_for(db: Session, user: dict, may) -> list[str]:
    """The D&D Beyond games askdnd follows for this person (`may(campaign)`: at that table, with the bridge on), so the
    extension tells askdnd about those only and nothing about any other game they open."""
    games: set[str] = set()
    for campaign in db.scalars(select(Campaign)):
        if not may(campaign):
            continue
        if campaign.ddb_campaign_id:
            games.add(campaign.ddb_campaign_id)
            continue
        games |= set(db.scalars(select(Character.ddb_campaign_id).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                                .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None),
                                       Character.copy_of_id.is_(None), Character.ddb_campaign_id.is_not(None))))
    return sorted(games)


def _picture(url) -> str | None:
    """A token's picture as the VTT draws it, kept only when it's D&D Beyond's own (an image askdnd's pages load)."""
    if not isinstance(url, str) or len(url) > 1000:
        return None
    u = urlparse(url)
    return url if u.scheme == "https" and (u.hostname or "").endswith(".dndbeyond.com") else None


def _clean(heard: dict | None, characters: dict[str, int]) -> dict | None:
    """What the extension heard, kept as askdnd shows it: each entry's name, kind, askdnd character (by its D&D Beyond
    id, in this campaign), initiative, hidden and whose turn, and where the VTT's combat sidebar keeps it (`group`,
    `gkey`: extension 0.12.0, so askdnd can set its number, app/initiative.py); the round and the turn, or `waiting`:
    the DM added the tokens and hasn't pressed Start Combat (0.12.0)."""
    if not heard or not isinstance(heard.get("order"), list):
        return None
    order = []
    for x in heard["order"][:60]:
        if not isinstance(x, dict):
            continue
        ddb_id = str(x.get("ddb_id") or "") or None
        init = x.get("initiative")
        monster = str(x.get("monster_id") or "")
        order.append({"key": str(x.get("key") or "")[:80], "name": str(x.get("name") or "?")[:80],
                      "kind": x.get("kind") if x.get("kind") in ("character", "companion") else "monster",
                      "monster": monster if monster.isdigit() else None,
                      "character": characters.get(ddb_id) if ddb_id else None,
                      "initiative": init if isinstance(init, (int, float)) else None,
                      "hidden": bool(x.get("hidden")), "active": bool(x.get("active")), "image": _picture(x.get("image")),
                      "group": str(x.get("group") or "")[:40] or None, "gkey": str(x.get("gkey") or "")[:80] or None})
    if heard.get("waiting"):
        return {"round": 0, "turn": 0, "waiting": True, "order": [{**x, "active": False} for x in order]}
    return {"round": _int(heard.get("round")), "turn": _int(heard.get("turn")), "order": order}


def _int(v) -> int:
    """A round or turn number as the extension says it (1 when it says something else)."""
    try:
        return max(1, int(v))
    except (TypeError, ValueError):
        return 1


def lock(db: Session, campaign: Campaign) -> None:
    """Hold this campaign's fight until the commit, and read it as it is now: each change reads the fight, adds to it and
    saves it whole, so two saved at the same moment lost one (a turn report and a death-save card: the card never
    reached anyone; architecture review, 2026-11-02, tests/test_fight.py). Every change to `Campaign.fight` starts here. FOR NO KEY UPDATE, as the bridge's
    own lock (ddb_bridge._lock, Sentry ASKDND-V2-5): it keeps out the other fight writers but not a new roll or other row
    that points at the campaign."""
    db.execute(select(Campaign.id).where(Campaign.id == campaign.id).with_for_update(key_share=True))
    db.refresh(campaign, ["fight", "fight_at"])


SWAPPED = 1.0  # seconds: reports this close can't be put in order by when they arrived (seen: under 20 ms apart)
_ended: dict[int, float] = {}  # per campaign, when the newest "no fight" taken reached askdnd
_newest: dict[int, float] = {}  # per campaign, when the newest report taken reached askdnd (one server process: Procfile)
_told: dict[tuple[int, str], int] = {}  # per campaign and VTT page, the newest report's number taken (issue 75)
_over: dict[tuple[int, str], int] = {}  # per campaign and VTT page, the number of its own newest "no fight" taken
_newest_page: dict[int, str] = {}  # per campaign, the page whose report is the newest taken ("": an unnumbered one)
PAGES_KEPT = 8  # (VTT pages remembered per campaign: a reload is a new page; the oldest are let go, so nobody can grow it)


def _tell(campaign_id: int, page: str, n: int) -> None:
    """This page's newest number, keeping only the campaign's last few pages."""
    _told.pop((campaign_id, page), None)
    _told[(campaign_id, page)] = n  # (re-inserted: the dict's order is most recently heard last)
    mine = [k for k in list(_told) if k[0] == campaign_id]  # (a copy: another campaign's report may be adding its own, issue 204)
    for k in mine[:-PAGES_KEPT]:
        del _told[k]
        _over.pop(k, None)


def _phase(f) -> str:
    """Whether a report, or the fight kept, is waiting for Start Combat, running, or no fight ("")."""
    if not isinstance(f, dict) or not isinstance(f.get("order"), list):
        return ""
    return "waiting" if f.get("waiting") else "running"


def heard(db: Session, campaign: Campaign, fight: dict | None, arrived: float | None = None, page: str = "", n: int | None = None) -> bool:
    """The VTT's fight now (None: no fight). True when it changed. Ignored while askdnd runs the fight itself.
    `page` and `n`: the VTT page that sent it and its number there (the extension from 0.13.0; issue 75): one older
    than the newest taken from that page is dropped, whatever order they arrived or got the lock in. A report with no
    number (an older extension) goes by `arrived`, when it reached askdnd (app/timing.py): one that came earlier and
    got the lock later is dropped (issue 70, Nov 22: "waiting" undid Start Combat), except that Start Combat holds in
    every order (issue 73): "running" and "waiting" within SWAPPED, running wins."""
    lock(db, campaign)
    page = page[:20]
    numbered = bool(page) and type(n) is int
    if numbered:
        key = (campaign.id, page)
        if n <= _told.get(key, 0):
            return False  # (sent before one already taken from this page)
    if arrived is not None:
        newest = _newest.get(campaign.id)
        if newest is not None:
            kept, said = _phase(campaign.fight), _phase(fight)
            # (this page's last word was its own End Combat, so what it numbers next is its next fight, whichever arrived
            # first and whoever else's page has said the end since: issue 260)
            anew = numbered and said == "running" and key in _over and _over[key] == _told.get(key)
            # Sent together, they arrive in any order and are handled in any other (issue 73): which came first says
            # nothing then, so running beats waiting. "waiting" can't follow a running fight that soon: End Combat says
            # "no fight" in between
            if said == "running" and arrived < _ended.get(campaign.id, arrived) and not anew:
                return False  # (a turn from before End Combat never brings that fight back)
            if abs(arrived - newest) < SWAPPED and {kept, said} == {"waiting", "running"}:
                if said == "waiting":
                    return False
            elif arrived < newest and not (numbered and _newest_page.get(campaign.id) == page) and not (anew and not kept):
                return False  # (arrived earlier, finished later: dropped, unless the newest taken is this page's own, which its
                # number has already put in order; across pages, End Combat and Start Combat still hold as above; the review of #582)
        if newest is None or arrived >= newest:
            _newest_page[campaign.id] = page if numbered else ""
        _newest[campaign.id] = arrived if newest is None else max(arrived, newest)
        if not _phase(fight):
            _ended[campaign.id] = arrived
            if numbered:
                _over[key] = n
    if numbered:
        _tell(campaign.id, page, n)
    if (campaign.fight or {}).get("source") == "askdnd":
        return False
    # A token is its D&D Beyond id's own character, before a test copy sharing its sheet (the bridge never works on one;
    # a test campaign holding only the copy still has it): which of the two it named came down to the database's order
    characters = {c.ddb_id: c.id for c in db.scalars(
        select(Character).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
        .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None), Character.ddb_id.is_not(None))
        .order_by(Character.copy_of_id.is_(None), Character.id))}  # (the last kept wins: originals last)
    now, prev = _clean(fight, characters), campaign.fight
    if now is not None:  # (numbers askdnd asked the VTT for and it doesn't show yet: app/initiative.py)
        initiative.overlay(now, prev)
        if initiative.on(campaign):
            initiative.follow_masters(db, campaign, now)
    fresh = campaign.fight_at is None or datetime.now(UTC) - campaign.fight_at > timedelta(minutes=10)
    if _order(now) == _order(prev) and (now or {}).get("sets") == (prev or {}).get("sets") and not fresh:
        return False
    settle(db, campaign, prev, now)
    return True


def settle(db: Session, campaign: Campaign, prev: dict | None, now: dict | None) -> None:
    """Keep the fight as it is now, from D&D Beyond's VTT or askdnd's own (app/table_fight.py): its reminders carry on,
    a new fight gets its own id, and a turn that began moves on what's timed by turns (follow), a creature's turn and
    its character's turn's bar."""
    if now is not None:
        now["reminders"], now["seq"] = list((prev or {}).get("reminders") or []), (prev or {}).get("seq", 0)
        now["id"] = (prev or {}).get("id") or now.get("id") or secrets.token_hex(4)
        ended, began = turn_begun(prev, now)
        if began:
            follow(db, campaign, ended, began, now)
            creature_turns(db, campaign, ended, began, now)
            starts_over(db, began, now, ended)
    campaign.fight, campaign.fight_at = now, datetime.now(UTC)


def starts_over(db: Session, began: str, now: dict, ended: str | None = None) -> None:
    """A character's turn began: its turn's bar starts over (app/turn_bar.py: movement, Action, Bonus Action and
    Reaction; the 2024 rules give a Reaction back at the start of your turn), keeping its scratch pad (Prepare your turn,
    Nov 13), which is for this turn; the turn that ended clears its own scratch pad."""
    key_of = {x.get("key"): x.get("character") for x in now.get("order") or []}
    if ended and (gone := key_of.get(ended)) and gone != key_of.get(began):
        ch = db.get(Character, gone)
        if ch is not None and (ch.turn or {}).get("pad"):
            ch.turn = {k: v for k, v in ch.turn.items() if k != "pad"} or None
    who = key_of.get(began)
    ch = db.get(Character, who) if who else None
    if ch is not None and ch.turn:
        lines = [{k: v for k, v in p.items() if k != "done"} for p in ch.turn.get("pad") or [] if isinstance(p, dict)]
        ch.turn = {"pad": lines} if lines else None


def turn_begun(prev: dict | None, now: dict) -> tuple[str | None, str | None]:
    """(ended, began): whose turn ended and whose began, the first time this fight reaches that turn; else (None, None).
    Every open VTT page tells askdnd each change (the DM's and each player's), and their word can arrive late or out of
    order, and the DM can press Previous and Next again (review, 2026-10-29): so each turn (its round and whose it is)
    counts once in a fight, remembered in `now` ("done", and "last": whose turn began last)."""
    kept = prev if prev and prev.get("order") else None  # (a fight that ended: the next one counts afresh)
    if kept is not None and "done" not in kept:  # (a fight heard before turns were remembered)
        last = active_key(kept)
        kept = {**kept, "done": [f"{kept['round']}:{last}"] if last else [], "last": last}
    done, last = list((kept or {}).get("done") or []), (kept or {}).get("last")
    began = active_key(now)
    mark = f"{now['round']}:{began}" if began else None
    now["done"], now["last"] = done, last
    if not mark or mark in done:
        return None, None
    now["done"], now["last"] = (done + [mark])[-300:], began
    return (last if last != began else None), began


def _order(f: dict | None):
    return None if f is None else (f.get("round"), f.get("turn"), f.get("order"))


def active_key(f: dict | None) -> str | None:
    """Whose turn it is in a fight: their key."""
    return next((x["key"] for x in f["order"] if x.get("active")), None) if f else None


def remind(f: dict, character: Character, kind: str, name: str, text: str, **more) -> None:
    # Ids only grow, also from one fight to the next (each browser shows a reminder once: those above the last it saw)
    f["seq"] = max(f.get("seq", 0) + 1, int(time.time() * 1000))
    f["reminders"] = (f.get("reminders") or [])[-19:] + [{"id": f["seq"], "at": datetime.now(UTC).isoformat(), "character": character.id,
                                                           "who": character.name, "kind": kind, "name": name, "text": text, **more}]


def _save_label(character: Character, ability: str) -> str:
    from app import characters as chars

    saves = (chars.character_summary(character) or {}).get("saves") or []
    return next((s.get("label", "") for s in saves if s.get("short") == ability), "")


def follow(db: Session, campaign: Campaign, ended: str | None, began: str | None, now: dict) -> None:
    """A turn ended or began (app/conditions.py, how long it lasts): each condition timed by it moves on; one that ran
    out is marked due, and its player and the DM are reminded (nothing ends by itself: Brett, 2026-10-29); a save at
    the end of someone's turn is a reminder as that turn begins, to roll it at its end; a dying character's turn starts
    with a reminder to roll its death save; Concentration counts its rounds on the caster's own turns."""
    if not ended and not began:
        return
    from app import characters as chars  # (they read the fight too)
    from app import ddb_bridge, death_saves

    keys = {x["character"]: x["key"] for x in now["order"] if x.get("character")}
    members = db.scalars(select(Character).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                         .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None))
                         .order_by(Character.id))  # (one order, so two of these can't deadlock on each other's rows)
    for ch in members:
        mine = keys.get(ch.id)
        if ch.conditions and any(c.get("lasts") for c in ch.conditions):
            out = []
            for c in ch.conditions:
                c, la = dict(c), c.get("lasts") or {}
                if la and not c.get("due"):
                    of = mine if (la.get("of") or {}).get("self") else (la.get("of") or {}).get("key")
                    kind = la.get("kind")
                    if kind == "endnext":
                        if ended and ended == of and c.get("armed"):
                            c["due"] = True
                        if began and began == of:
                            c["armed"] = True
                    elif kind == "startnext" and began and began == of:
                        c["due"] = True
                    elif kind == "rounds" and began:
                        if not c.get("began"):
                            c["began"], c["left"] = began, la["n"]  # (begun outside a heard fight: counted from now)
                        elif began == c["began"]:
                            c["left"] = c.get("left", la["n"]) - 1
                            c["due"] = c["left"] <= 0
                    elif kind == "save" and began and began == of:  # rolled at its end, said as it begins (Brett, 2026-10-29)
                        remind(now, ch, "save", c["name"], f"{la['ability']} save, DC {la['dc']}, at the end of this turn, to end {c['name']}",
                                ability=la["ability"], dc=la["dc"], mod=_save_label(ch, la["ability"]))
                    if c.get("due"):
                        remind(now, ch, "ends", c["name"], f"{c['name']} ends now" + (f": its {la['n']} rounds are up" if kind == "rounds" else ""))
                out.append(c)
            ch.conditions = out
        if mine and began == mine and ch.readied:  # Ready lasts until your turn starts (app/readying.py)
            remind(now, ch, "readied", ch.readied.get("name") or "Readied",
                   f"{ch.readied.get('name') or 'your readied action'} wasn't used: a readied action lasts until your turn starts")
            ch.readied = None
        if mine and began == mine:  # dying: a death save starts the turn (app/death_saves.py)
            st = death_saves.state(ddb_bridge.as_shown(db, ch, chars.character_summary(ch)))
            if death_saves.rolling(st):
                remind(now, ch, "death", "Death save", f"roll your death save ({st['success']} ✓ · {st['fail']} ✗)")
        conc = dict(ch.concentration or {})
        if conc.get("rounds") and mine and began == mine and not conc.get("due"):
            conc["round"] = int(conc.get("round") or 1) + 1
            if conc["round"] > conc["rounds"]:
                conc["round"], conc["due"] = conc["rounds"], True
                remind(now, ch, "conc", "Concentration", f"{conc.get('spell') or 'Concentration'}: its time is up")
            ch.concentration = conc


# ------------------------------------------------------------------ creatures in the fight (Your creatures, slice 3)
# Brett, 2026-11-04 (Creatures as Characters board 4: "not forgotten"): each character's creatures that are here join
# the fight. A familiar has its own Initiative: it's the VTT's own companion token when the DM added one (matched by its
# name, since the VTT says nothing else of it; a monster token only by a name its player gave it, never an enemy Owl),
# else it's listed under its master, saying so. One that shares its master's Initiative (a Homunculus, a summon) is
# listed right after its master. Its turn is a corner card for its master's player (and the DM, to know).


def creatures_here(db: Session, campaign: Campaign) -> list[dict]:
    """The campaign's characters' creatures that are here: {"master" (Character), "k" (its card, placed, with its
    picture)}, masters in id order."""
    from app import characters as chars
    from app import creatures, pictures, vtt

    if not vtt.on(campaign, "creatures"):
        return []
    out = []
    members = db.scalars(select(Character).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                         .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None)).order_by(Character.id))
    for ch in members:
        sheet = chars.character_summary(ch)
        pics = pictures.creature_urls(db, [ch.id]) if sheet else {}
        for c in creatures.in_play(ch, sheet):
            if creatures.where(ch, c) != "here":
                continue
            k = creatures.placed(ch, creatures.card(sheet, c), c)
            pic = pics.get((ch.id, pictures.creature_key(c)))
            out.append({"master": ch, "k": {**k, "picture": pic["thumb"] if pic else k["picture"]}})
    return out


def _named(k: dict) -> bool:
    return bool(k["name"]) and k["name"] != k["kind"]


def matched(order: list[dict], here: list[dict]) -> dict[str, dict]:
    """{VTT key: one of `here`}: the VTT's own token for a creature (a companion token by its name or form, a monster
    token only by a name its player gave it)."""
    out, taken = {}, set()
    for x in order:
        if x.get("kind") == "character" or x.get("character"):
            continue
        name = " ".join(str(x.get("name") or "").lower().split())
        for i, h in enumerate(here):
            k = h["k"]
            if i in taken:
                continue
            names = {k["name"].lower()} | ({k["kind"].lower()} if x.get("kind") == "companion" else set())
            if name in names and (x.get("kind") == "companion" or _named(k)):
                out[x["key"]], taken = h, taken | {i}
                break
    return out


def _entry(h: dict, sub: bool) -> dict:
    k, m = h["k"], h["master"]
    return {"creature": {"master": m.id, "master_name": m.name, "id": k["id"], "role": k["role"], "hp": k["hp"], "ac": k["ac"],
                         "turn": k["turn_short"], "own": k["own_initiative"], "picture": k["picture"]},
            "sub": sub, "whose": f"{m.name}'s {k['role']}"}


def with_creatures(db: Session, campaign: Campaign, order: list[dict]) -> list[dict]:
    """The order with the campaign's creatures in it: the VTT's own token for one marked as it, and each other one right
    after its master (`sub`); a familiar the VTT hasn't got says it needs its own Initiative there."""
    here = creatures_here(db, campaign)
    if not here:
        return order
    found = matched(order, here)
    placed_ids = {id(h) for h in found.values()}
    out = []
    for x in order:
        out.append({**x, **_entry(found[x["key"]], False)} if x.get("key") in found else x)
        if x.get("character"):
            for h in here:
                if h["master"].id == x["character"] and id(h) not in placed_ids:
                    k = h["k"]
                    out.append({"key": f"cr:{h['master'].id}:{k['id']}", "name": k["name"], "kind": "companion", "monster": None,
                                "character": None, "initiative": None if k["own_initiative"] else x.get("initiative"),
                                "hidden": False, "active": False, "image": None, **_entry(h, True),
                                "missing": k["own_initiative"]})
    return out


def creature_turns(db: Session, campaign: Campaign, ended: str | None, began: str | None, now: dict) -> None:
    """A creature's turn, as a corner card for its master's player (and the DM): one sharing its master's Initiative
    when its master's turn ends; a familiar when the VTT's own token for it begins its turn."""
    here = creatures_here(db, campaign)
    if not here:
        return
    keys = {x["character"]: x["key"] for x in now["order"] if x.get("character")}
    found = matched(now["order"], here)
    for h in here:
        k, m = h["k"], h["master"]
        if not k["own_initiative"] and ended and keys.get(m.id) == ended:
            remind(now, m, "creature", k["name"], f"{k['name']}'s turn, right after {m.name}'s: {k['turn']}", creature=k["id"])
    if began in found:
        h = found[began]
        remind(now, h["master"], "creature", h["k"]["name"], f"{h['k']['name']}'s turn: {h['k']['turn']}", creature=h["k"]["id"])


def shown(campaign: Campaign | None, dm: bool, mine: set[int] = frozenset()) -> dict | None:
    """The fight as this person sees it, or None (no fight, or not heard for STALE): {"round", "turn", "order",
    "now" (whose turn: the entry), "next" (the entry after it), "yours" (it's one of `mine`'s turn), "next_yours",
    "reminders" (theirs: each says "mine" when it's one of their characters'), "waiting" (the DM added the tokens and
    combat hasn't started: whoever has rolled, and no one's turn yet; extension 0.12.0)}."""
    if campaign is None or not campaign.fight or not campaign.fight_at:
        return None
    f = campaign.fight
    if f.get("source") != "askdnd" and datetime.now(UTC) - campaign.fight_at > STALE:  # (askdnd's own runs until the DM ends it)
        return None
    if f.get("waiting") and not initiative.on(campaign) and f.get("source") != "askdnd":  # (before Start Combat, only with Initiative from askdnd)
        return None
    order = [x for x in f["order"] if dm or not x["hidden"]]
    if not order:
        return None
    full, waiting = f["order"], bool(f.get("waiting"))
    i = next((n for n, x in enumerate(full) if x["active"]), 0)
    now = full[i] if full and not waiting else None
    nxt = None if waiting else next((full[(i + k) % len(full)] for k in range(1, len(full) + 1) if dm or not full[(i + k) % len(full)]["hidden"]), None)
    seen_now = now if now and (dm or not now["hidden"]) else None
    # A reminder (follow) is for that character's player and the DM (Brett, 2026-10-29)
    reminders = [{**r, "mine": r["character"] in mine} for r in f.get("reminders") or [] if dm or r["character"] in mine]
    return {"id": f.get("id", ""), "source": f.get("source") or "ddb", "place": f.get("place"), "round": f["round"], "turn": f["turn"], "waiting": waiting, "order": order, "now": seen_now, "next": nxt,
            "yours": bool(seen_now and seen_now.get("character") in mine),
            "next_yours": bool(nxt and nxt.get("character") in mine and nxt is not now), "reminders": reminders}


def for_person(db: Session, campaign: Campaign | None, email: str | None) -> dict | None:
    """shown() for someone at the table: their own characters' turns are "yours"; the DM (and admins) see hidden tokens."""
    if campaign is None or not email:
        return None
    me = access.user_id(email)
    mine = set(db.scalars(select(Character.id).where(Character.owner_id == me))) if me else set()
    f = shown(campaign, access.allows("fight_hidden", access.level(email), access.role(email, campaign.id)), mine)
    if f:  # a character's picture is its portrait, as on its own page; a creature's, its token's, else its Monster
        from app import characters as chars  # Manual art (rules_data.pictures, by D&D Beyond's monster id)
        from app import rules_data
        from app import wild_shape as ws

        ids = {x["character"] for x in f["order"] if x.get("character")}
        found = list(db.scalars(select(Character).where(Character.id.in_(ids)))) if ids else []
        sheets = {c.id: chars.character_summary(c) or {} for c in found}
        # A character in a Wild Shape form shows as the form: its picture, and "(Polar Bear)" after the name (Nov 3)
        forms = {c.id: c.wild_shape for c in found if c.wild_shape}
        pool = ws.beasts(db, campaign.id) if forms else ()
        beast_art = {n: (ws.catalog_beast(n, pool) or {}).get("image") or "" for n in set(forms.values())}
        art = {str(p["ddb_id"]): p["image"] for p in rules_data.pictures().values() if p.get("ddb_id") and p.get("image")}
        f["order"] = [{**x, "form": forms.get(x.get("character"), ""),
                       "picture": beast_art.get(forms.get(x.get("character"), "")) or sheets.get(x.get("character"), {}).get("portrait") or x.get("image") or art.get(x.get("monster") or ""),
                       # a character at 0 Hit Points (app/death_saves.py): its token striped, "0 HP"
                       "down": ((sheets.get(x.get("character")) or {}).get("hit_points") or {}).get("current") == 0}
                      for x in f["order"]]
        f["order"] = [{**x, "picture": x["creature"]["picture"] or x.get("picture")} if x.get("creature") else x
                      for x in with_creatures(db, campaign, f["order"])]
        now = next((i for i, x in enumerate(f["order"]) if x.get("active")), None)
        f["next"] = f["order"][(now + 1) % len(f["order"])]["name"] if now is not None and len(f["order"]) > 1 else ""  # (those this person sees)
        # The DM moves fighters in the order (Initiative from askdnd): a row's handle, ↑ ↓ and its number
        f["can_order"] = (initiative.on(campaign) or f["source"] == "askdnd") and access.allows("fight_order", access.level(email), access.role(email, campaign.id))
        # (not a creature that acts right after its master: it moves with it)
        f["order"] = [{**x, "moves": f["can_order"] and not x.get("sub") and not (x.get("creature") and not x["creature"].get("own"))}
                      for x in f["order"]]
    return f


def _load_from_db(campaign_id: int, email: str | None) -> dict | None:
    from app.db import SessionLocal

    with SessionLocal() as db:
        return for_person(db, db.get(Campaign, campaign_id), email)


# Character pages and Party draw the band (templating.fight_now), with their own short session;
# tests point it at their session
loader: Callable[[int, str | None], dict | None] = _load_from_db


def timing(campaign: Campaign | None, character_id: int, entry: dict) -> dict:
    """How a condition's time shows on its pill and badge (app/conditions.py): {"short", "long", "soon": it ends or asks
    for its save on the turn running now, or ran out}."""
    from app import conditions as cond

    la = entry.get("lasts") or {}
    f = campaign.fight if campaign is not None and campaign.fight and shown(campaign, dm=True) else None
    active = active_key(f)
    mine = next((x["key"] for x in (f or {}).get("order", []) if x.get("character") == character_id), None)
    of = mine if (la.get("of") or {}).get("self") else (la.get("of") or {}).get("key")
    now = bool(active and active == of and ((la.get("kind") == "endnext" and entry.get("armed")) or la.get("kind") == "save"))
    return {"short": cond.lasts_short(entry, now=now and la.get("kind") == "endnext"), "long": cond.lasts_long(entry),
            "soon": bool(entry.get("due")) or now}

