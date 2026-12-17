"""The extension's listener on D&D Beyond's VTT page (extension/askdnd-bridge/vtt-page.js) in a real browser: fed the
VTT's own messages, in the shapes its game server sends them (read Oct 29), it tells askdnd the fight as the VTT
shows it. Brett, 2026-10-29: two characters added mid-fight were missed; adding someone is two steps in the VTT
(into the encounter, then into combat), and both are followed."""

import json
from pathlib import Path

LISTENER = Path(__file__).parent.parent.parent / "extension/askdnd-bridge/vtt-page.js"
VTT = "https://www.dndbeyond.com/games/1"  # (a stand-in at D&D Beyond's address: the listener runs there, never on askdnd)


def vtt_page(page):
    """The listener on a stand-in VTT page, as the extension runs it on D&D Beyond's (not on askdnd's pages, whose
    Content Security Policy rightly refuses a socket to D&D Beyond)."""
    page.context.route(VTT, lambda r: r.fulfill(status=200, content_type="text/html", body="<!doctype html><title>VTT</title><main>Stand-in VTT</main>"))
    page.context.add_init_script(path=str(LISTENER))
    page.goto(VTT)


def sync():
    tokens = {"t-vi": {"name": "Vi", "type": "CHARACTER", "entityId": 172836541, "hidden": False},
              "t-ogre": {"name": "Ogre", "type": "MONSTER", "entityId": 4904825, "hidden": False}}
    encounter = {"groups": {"Enemy": {"4904825": {"tokenIds": ["t-ogre"], "initiative": 9, "initiativeBonus": -1}},
                            "Party Member": {"t-vi": {"tokenIds": ["t-vi"], "initiative": 11, "initiativeBonus": 1}}},
                 "round": 4, "turn": 1,
                 "combat": {"activeId": "t-vi", "combatants": [{"tokenId": "t-vi", "initiative": 11, "initiativeBonus": 1},
                                                              {"tokenId": "t-ogre", "initiative": 9, "initiativeBonus": -1}]}}
    return {"type": "SYNC", "payload": {"game": {"tokens": {"ids": list(tokens), "entities": tokens}, "encounter": encounter}}}


def act(kind, payload=None):
    return {"type": kind, "meta": {"source": "SERVER"}, **({"payload": payload} if payload is not None else {})}


def listening(page):
    """The listener on a stand-in VTT page with a game connection that never connects; returns send(*messages): each
    as the game server would send it, then what askdnd was last told, (round, names with * on whose turn)."""
    vtt_page(page)
    page.evaluate("""() => {
        window.told = [];
        addEventListener('message', e => { if (e.data && e.data.askdndBridge === 'from-vtt') window.told.push(e.data.fight); });
        window.sent = [];  // (what the page sends its game server: kept here, as the socket never connects)
        WebSocket.prototype.send = function (d) { window.sent.push(String(d)); };
        window.vtt = new WebSocket('wss://games.dndbeyond.com.invalid/test');  // (never connects: only its messages matter)
        Object.defineProperty(window.vtt, 'readyState', { value: 1 });
        window.vtt.addEventListener('error', () => {});
    }""")

    def send(*messages):
        before = page.evaluate("window.told.length")
        for m in messages:
            page.evaluate("m => window.vtt.dispatchEvent(new MessageEvent('message', {data: m}))", json.dumps(m))
        page.wait_for_function(f"window.told.length > {before}")
        f = page.evaluate("window.told[window.told.length - 1]")
        return f and (f["round"], [x["name"] + ("*" if x["active"] else "") for x in f["order"]])
    return send


def test_the_listener_follows_the_fight_as_the_vtt_does(people):
    player = people("player")
    player.allow("games.dndbeyond.com.invalid")  # (the stand-in game server's address: never meant to connect)
    page = player.page
    send = listening(page)
    assert send(sync()) == (4, ["Vi*", "Ogre"])
    assert send(act("INCREMENT_COMBAT_TURN")) == (4, ["Vi", "Ogre*"])
    # Two characters added mid-fight: on the map, into the encounter (waiting), their initiative, then into combat
    send(act("TOKEN_ADD", {"id": "t-cole", "name": "Cole", "type": "CHARACTER", "entityId": 75423618,
                          "imageUrl": "https://www.dndbeyond.com/avatars/cole.png"}),
         act("TOKEN_ADD", {"id": "t-trah", "name": "Trah", "type": "CHARACTER", "entityId": 135831636}),
         act("ADD_TO_ENCOUNTER", ["t-cole", "t-trah"]),
         act("UPDATE_INITIATIVE", [{"group": "Pending", "key": "t-cole", "initiative": 15}, {"group": "Pending", "key": "t-trah", "initiative": 5}]),
         act("INCREMENT_COMBAT_TURN"), act("DECREMENT_COMBAT_TURN"))  # (a tell() for the line below to follow)
    assert send(act("ADD_TO_COMBAT", ["t-cole", "t-trah"])) == (4, ["Cole", "Vi", "Ogre*", "Trah"])  # sorted; still the Ogre's turn
    f = page.evaluate("window.told[window.told.length - 1]")
    assert f["turn"] == 3 and f["order"][0]["ddb_id"] == "75423618" and f["order"][0]["kind"] == "character"
    assert f["order"][0]["image"] == "https://www.dndbeyond.com/avatars/cole.png"  # the picture the VTT draws it with
    ogre = next(x for x in f["order"] if x["name"] == "Ogre")
    assert ogre["kind"] == "monster" and ogre["monster_id"] == "4904825" and f["order"][0]["monster_id"] is None
    assert send(act("INCREMENT_COMBAT_TURN")) == (4, ["Cole", "Vi", "Ogre", "Trah*"])
    assert send(act("INCREMENT_COMBAT_TURN")) == (5, ["Cole*", "Vi", "Ogre", "Trah"])
    assert send(act("UPDATE_INITIATIVE", [{"group": "Enemy", "key": "4904825", "initiative": 20}])) == (5, ["Ogre", "Cole*", "Vi", "Trah"])
    assert send(act("REMOVE_FROM_ENCOUNTER", {"entityKey": "t-trah", "group": "Party Member"})) == (5, ["Ogre", "Cole*", "Vi"])
    assert send(act("TOKEN_DELETE", "t-ogre")) == (5, ["Cole*", "Vi"])  # taken off the map
    assert send(act("END_COMBAT")) is None  # (the sidebar starts again from Add all tokens: captured on the Mac Mini, Nov 4)
    # Before Start Combat (0.12.0, Initiative from askdnd): who the DM added is told as waiting, with where the sidebar
    # keeps each, and their numbers as they're rolled
    assert send(act("ADD_TO_ENCOUNTER", ["t-vi", "t-cole"])) == (0, ["Cole", "Vi"])  # (no numbers yet: by name, as the VTT ties)
    assert send(act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "t-cole", "initiative": 15}])) == (0, ["Cole", "Vi"])
    f = page.evaluate("window.told[window.told.length - 1]")
    assert f["waiting"] is True and (f["order"][0]["group"], f["order"][0]["gkey"], f["order"][0]["initiative"]) == ("Party Member", "t-cole", 15)
    assert send(act("START_COMBAT")) == (1, ["Cole*", "Vi"])  # from the groups, as the VTT starts one
    assert page.evaluate("window.__askdndVtt.log") == []  # every action known


def test_on_the_dms_page_a_number_askdnd_hands_it_goes_out_as_the_pages_own(people):
    """0.12.0 (captured on the Mac Mini, Nov 4): the VTT takes UPDATE_INITIATIVE only with the connection's own client id,
    the one its CONNECT message carried; a number askdnd hands the page goes out so, and nothing goes before that."""
    player = people("player")
    player.allow("games.dndbeyond.com.invalid")  # (the stand-in game server's address: never meant to connect)
    page = player.page
    vtt_page(page)
    page.evaluate("""() => {
        window.sent = [];
        WebSocket.prototype.send = function (d) { window.sent.push(String(d)); };
        window.vtt = new WebSocket('wss://games.dndbeyond.com.invalid/test');
        Object.defineProperty(window.vtt, 'readyState', { value: 1 });
        window.vtt.addEventListener('error', () => {});
    }""")
    ask = "s => window.postMessage({askdndBridge: 'to-vtt', type: 'set', sets: s}, location.origin)"
    page.evaluate(ask, [{"group": "Party Member", "key": "t-vi", "initiative": 14}])
    page.wait_for_timeout(300)
    assert page.evaluate("window.sent") == []  # (no CONNECT yet: it doesn't know who it is)
    page.evaluate("""() => window.vtt.send(JSON.stringify({type: 'CONNECT', meta: {source: 'CLIENT', clientActionIndex: 0, clientId: 'c-1'}}))""")
    page.evaluate(ask, [{"group": "Party Member", "key": "t-vi", "initiative": 14}, {"group": "x", "key": "y", "initiative": "no"}])
    page.wait_for_function("window.sent.length >= 2")
    page.wait_for_timeout(300)
    sent = [json.loads(x) for x in page.evaluate("window.sent")]
    assert len(sent) == 2  # (the CONNECT, then one: a set that isn't a number is left out)
    m = sent[1]
    assert (m["type"], m["meta"]["clientId"], m["meta"]["clientActionIndex"], m["payload"]) == \
        ("UPDATE_INITIATIVE", "c-1", 1, [{"group": "Party Member", "key": "t-vi", "initiative": 14}])


def test_the_order_is_the_vtts_own_with_creatures_and_ties(people):
    """Issue 414 (the Mac Mini, Dec 17): the VTT files a creature without a name of its own (a Homunculus, a familiar)
    under its creature's id, and its Start Combat counts no number as 0 (Number()) before its tie-breaks. The listener
    filed the Homunculus under its token's id, so the number set for it never landed, and askdnd's turn was one off the
    VTT's after it. The order here is the one the VTT's own reducer and comparison make (read from its script)."""
    player = people("player")
    player.allow("games.dndbeyond.com.invalid")  # (the stand-in game server's address: never meant to connect)
    send = listening(player.page)
    tokens = {"t-zombie": {"name": "Zombie", "type": "MONSTER", "entityId": 4900001},
              "t-vi": {"name": "Vi", "type": "CHARACTER", "entityId": 172836541},
              "t-hom": {"name": "Homunculus Servant", "type": "COMPANION", "entityId": 25936701},
              "t-spurt": {"name": "Spurt the Sorcerer", "type": "CHARACTER", "entityId": 75423618},
              "t-owl": {"name": "Owl", "type": "COMPANION", "entityId": 25982053}}
    game = {"tokens": {"ids": list(tokens), "entities": tokens}, "encounter": None}
    send({"type": "SYNC", "payload": {"game": game}}, act("ADD_TO_ENCOUNTER", list(tokens)))
    f = player.page.evaluate("window.__askdndVtt.groups")
    assert set(f["Party Member"]) == {"t-vi", "t-spurt", "25936701", "25982053"}  # (creatures by their creature's id)
    assert set(f["Enemy"]) == {"4900001"}
    send(act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "t-vi", "initiative": 15},
                                   {"group": "Party Member", "key": "t-spurt", "initiative": 12},
                                   {"group": "Party Member", "key": "25936701", "initiative": 12},
                                   {"group": "Enemy", "key": "4900001", "initiative": 0}]),
         act("UPDATE_INITIATIVE_BONUS", [{"group": "Party Member", "key": "t-spurt", "initiativeBonus": 2},
                                         {"group": "Party Member", "key": "25936701", "initiativeBonus": 2},
                                         {"group": "Enemy", "key": "4900001", "initiativeBonus": -2}]),
         act("INCREMENT_COMBAT_TURN"))  # (a tell() for the line below to follow)
    # 12 and +2 each: by name. The Owl has no number (0, +0) and the Zombie 0, -2: the bonus decides
    order = ["Vi*", "Homunculus Servant", "Spurt the Sorcerer", "Owl", "Zombie"]
    assert send(act("START_COMBAT")) == (1, order)
    f = player.page.evaluate("window.told[window.told.length - 1]")
    assert [x["initiative"] for x in f["order"]] == [15, 12, 12, None, 0]  # (no number still shows as none)
    assert send(act("INCREMENT_COMBAT_TURN"), act("INCREMENT_COMBAT_TURN")) == (1, ["Vi", "Homunculus Servant", "Spurt the Sorcerer*", "Owl", "Zombie"])
    # A familiar added mid-fight waits in Pending under its creature's id, then joins with the number set there
    tokens2 = {"id": "t-cat", "name": "Cat", "type": "COMPANION", "entityId": 25990000}
    send(act("TOKEN_ADD", tokens2), act("ADD_TO_ENCOUNTER", ["t-cat"]),
         act("UPDATE_INITIATIVE", [{"group": "Pending", "key": "25990000", "initiative": 13}]),
         act("INCREMENT_COMBAT_TURN"), act("DECREMENT_COMBAT_TURN"))  # (waiting isn't told: a tell() to follow)
    assert send(act("ADD_TO_COMBAT", ["t-cat"])) == (1, ["Vi", "Cat", "Homunculus Servant", "Spurt the Sorcerer*", "Owl", "Zombie"])
    # One it never heard of (a token pasted in the VTT, until a page reopens) counts for turns but isn't told
    send(act("ADD_TO_ENCOUNTER", ["t-pasted"]),  # (mid-fight: waiting, not told)
         act("UPDATE_INITIATIVE", [{"group": "Pending", "key": "undefined", "initiative": 30}]),
         act("INCREMENT_COMBAT_TURN"), act("DECREMENT_COMBAT_TURN"))
    assert send(act("ADD_TO_COMBAT", ["t-pasted"])) == (1, ["Vi", "Cat", "Homunculus Servant", "Spurt the Sorcerer*", "Owl", "Zombie"])
    f = player.page.evaluate("window.told[window.told.length - 1]")
    assert f["turn"] == 5  # (the VTT's own count, the pasted one first)
    # A number changed mid-fight to tie: the bonus it started with decides (the VTT never changes a fighter's bonus
    # mid-fight), and whose turn it is stays theirs
    assert send(act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "25982053", "initiative": 12}])) == \
        (1, ["Vi", "Cat", "Homunculus Servant", "Spurt the Sorcerer*", "Owl", "Zombie"])  # (the Owl's +0 under their +2)
    assert player.page.evaluate("window.__askdndVtt.log") == []



def test_naming_pasting_and_clearing_the_fight_as_the_vtt_does(people):
    """Issue 414 (the independent review of #661): a token the DM names moves to an entry of its own, with its creature's
    number, so a number askdnd sets for it lands; a token pasted on the map is known by its new id; one added mid-fight
    is told with the VTT's own fallback (its group by type, its token's id); and when the last one leaves, the groups go
    too, so the next Start Combat has no one who left (the VTT's resetEncounterIfEmpty)."""
    player = people("player")
    player.allow("games.dndbeyond.com.invalid")  # (the stand-in game server's address: never meant to connect)
    page = player.page
    send = listening(page)
    hom = "0b0d6c1e-1111-4222-8333-944455556666"
    tokens = {"t-vi": {"name": "Vi", "type": "CHARACTER", "entityId": 172836541},
              hom: {"name": "Homunculus Servant", "type": "COMPANION", "entityId": 25936701, "displayName": None}}
    game = {"tokens": {"ids": list(tokens), "entities": tokens}, "encounter": None}
    groups = "window.__askdndVtt.groups['Party Member'] || {}"
    send({"type": "SYNC", "payload": {"game": game}}, act("ADD_TO_ENCOUNTER", list(tokens)))
    send(act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "25936701", "initiative": 11}]))
    assert set(page.evaluate(groups)) == {"t-vi", "25936701"}
    # Named "Pip": its own entry under its token's id, keeping its number; un-named again, back under its creature's
    send(act("TOKEN_SET_DISPLAY_NAME", {"id": hom, "displayName": "Pip"}), act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "t-vi", "initiative": 15}]))
    g = page.evaluate(groups)
    assert set(g) == {"t-vi", hom} and g[hom]["initiative"] == 11
    f = page.evaluate("window.told[window.told.length - 1]")
    assert next(x for x in f["order"] if x["key"] == hom)["gkey"] == hom  # (what askdnd sends a number back by)
    send(act("TOKEN_SET_DISPLAY_NAME", {"id": hom, "displayName": None}), act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "t-vi", "initiative": 14}]))
    g = page.evaluate(groups)
    assert set(g) == {"t-vi", "25936701"} and g["25936701"]["initiative"] == 11
    # Pasted: a copy of the Homunculus, known by its new id, filed with its creature
    send(act("PASTE_CLIPBOARD", {"targetPosition": [0, 0], "newItemIds": ["t-copy"], "sourceWorldScale": 1,
                                 "clipboardItems": [{"type": "token", "relativePosition": [0, 0], "data": {**tokens[hom], "id": hom}}]}),
         act("ADD_TO_ENCOUNTER", ["t-copy"]), act("UPDATE_INITIATIVE", [{"group": "Party Member", "key": "t-vi", "initiative": 15}]))
    assert page.evaluate(groups)["25936701"]["tokenIds"] == [hom, "t-copy"]
    assert send(act("START_COMBAT")) == (1, ["Vi*", "Homunculus Servant", "Homunculus Servant"])
    # Added mid-fight, then in no group: told under its type's group and its own token, as the VTT finds it
    send(act("TOKEN_ADD", {"id": "t-ogre", "name": "Ogre", "type": "MONSTER", "entityId": 4904825}),
         act("ADD_TO_ENCOUNTER", ["t-ogre"]), act("UPDATE_INITIATIVE", [{"group": "Pending", "key": "4904825", "initiative": 20}]),
         act("INCREMENT_COMBAT_TURN"))
    assert send(act("ADD_TO_COMBAT", ["t-ogre"]))[1][0] == "Ogre"
    f = page.evaluate("window.told[window.told.length - 1]")
    assert (f["order"][0]["group"], f["order"][0]["gkey"]) == ("Enemy", "t-ogre")
    # Everyone taken off the map: the fight ends and its groups go, so Start Combat after has only who's added again
    assert send(act("MULTI_SELECT_DELETE", ["t-vi", hom, "t-copy", "t-ogre"])) is None
    assert page.evaluate("window.__askdndVtt.groups") == {}
    send(act("TOKEN_ADD", {"id": "t-cole", "name": "Cole", "type": "CHARACTER", "entityId": 75423618}), act("ADD_TO_ENCOUNTER", ["t-cole"]))
    assert send(act("START_COMBAT")) == (1, ["Cole*"])
    assert page.evaluate("window.__askdndVtt.log") == []
