// Runs inside D&D Beyond's VTT page (/games/<campaign>; manifest.json, in the page's own world from the start), as the
// signed-in person. It listens (Brett, 2026-10-29: askdnd hears the initiative order): the VTT's game server sends this
// page the whole game when it connects (SYNC) and then each change as a named action (docs/plans/2026-10-24-play-state.md).
// The fight's part is kept here, the way the VTT keeps it, and passed on to askdnd whenever it changes: the order, the
// round, whose turn, and before Start Combat who's waiting with what they rolled (0.12.0).
//
// It writes one thing, initiative numbers (0.12.0; Brett, Nov 4: docs/mockups/initiative/, DECISIONS): on the DM's page
// only, the numbers askdnd hands it (a familiar's roll, a Homunculus put right after its master, the DM's drag in askdnd),
// each as D&D Beyond's own UPDATE_INITIATIVE on this page's game connection, as the DM typing it in the sidebar sends.
//
// Who's in the fight comes in two steps, as in the VTT: someone added to the encounter waits in a group (mid-fight,
// "Pending") with their initiative, and joins the order when the DM adds them to combat, the order sorted again
// (Brett, 2026-10-29: two characters added mid-fight were missed while only the order itself was followed). So the
// groups are followed too. Each action does what the VTT's own does (its reducer, read Oct 29 and again Dec 17), to
// the letter where the order depends on it: the same keys, the same numbers (Number(), so a creature without a number
// counts as 0 and the VTT's tie-breaks decide), the same comparison, sorted by the same engine, so Next Turn lands on
// the same one (issue 414: a Homunculus and an Owl the VTT filed under their creature's id, missed here, put every turn
// after them one off). One askdnd doesn't know is kept in `log`, and the next SYNC (any VTT page opening) puts
// everything right.
(() => {
  if (window.__askdndVtt) return;
  const V = window.__askdndVtt = { fight: null, groups: {}, tokens: {}, log: [] };
  const post = m => window.postMessage({ askdndBridge: 'from-vtt', ...m }, location.origin);
  const FIGHT = /COMBAT|INITIATIVE|ENCOUNTER|TURN|TOKEN|MULTI_SELECT_DELETE|PASTE_CLIPBOARD/;

  // What askdnd is told: each in the order with its name, its picture, a character's D&D Beyond id, whether the DM hid
  // it, and where the combat sidebar keeps it (group, gkey: what an initiative number is set by); before Start Combat,
  // everyone the DM added, as the sidebar lists them (`waiting`)
  function told() {
    const f = V.fight;
    let list = f ? f.combatants : [];
    if (!f) {  // (as Start Combat will order them)
      for (const [group, entries] of Object.entries(V.groups)) {
        if (group === 'Pending') continue;
        for (const e of Object.values(entries || {})) for (const t of e.tokenIds || [])
          if (V.tokens[t]) list.push(fighter(t, e.initiative, e.initiativeBonus));
      }
      if (!list.length) return null;
      list.sort(before);
    }
    list = list.filter(x => V.tokens[x.tokenId]);  // (one it never heard of, a token pasted in the VTT: counted for turns, not told)
    const counts = {};
    list.forEach(x => { const t = V.tokens[x.tokenId] || {}; counts[t.entityId] = (counts[t.entityId] || 0) + 1; });
    const order = list.map(x => {
      const t = V.tokens[x.tokenId] || {}, at = entryOf(x.tokenId) || (f ? { group: home(t.type), key: x.tokenId } : null);  // (one added mid-fight is in no group: the VTT sets its number by its token)
      return { key: x.tokenId, name: (t.name || '?') + (counts[t.entityId] > 1 && t.nameSuffix ? ' ' + t.nameSuffix : ''),
        kind: t.type === 'CHARACTER' ? 'character' : t.type === 'MONSTER' ? 'monster' : 'companion',  // (the VTT's "Enemy" is its monsters)
        ddb_id: t.type === 'CHARACTER' ? String(t.entityId) : null, monster_id: t.type === 'MONSTER' && t.entityId ? String(t.entityId) : null,
        initiative: x.shown === undefined ? num(x.initiative) : x.shown, hidden: !!t.hidden, active: !!f && x.tokenId === f.activeId,
        image: t.customImageUrl || t.imageUrl || t.fallbackImageUrl || null,  // (the picture the VTT draws it with)
        group: at ? at.group : null, gkey: at ? at.key : null };
    });
    return f ? { round: f.round, turn: f.turn, order } : { waiting: true, round: 0, turn: 0, order };
  }
  let last = '';
  function tell() { const t = told(); const s = JSON.stringify(t); if (s === last) return; last = s; post({ type: 'fight', fight: t }); }

  const num = v => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? null : Number(v));
  // One in the fight as the VTT keeps it (Number(): no number is 0, none at all NaN), and the number askdnd shows for
  // it (none: "—")
  const fighter = (tokenId, initiative, bonus) => ({ tokenId: String(tokenId), initiative: Number(initiative), initiativeBonus: Number(bonus), shown: num(initiative) });
  function keepToken(id, t) {
    if (!t) return;
    const known = V.tokens[id] || (V.tokens[id] = {});
    for (const k of ['name', 'displayName', 'type', 'entityId', 'hidden', 'nameSuffix', 'customImageUrl', 'imageUrl', 'fallbackImageUrl']) if (t[k] !== undefined) known[k] = t[k];
  }
  function fromGame(game) {
    V.tokens = {};
    for (const [id, t] of Object.entries((game.tokens && game.tokens.entities) || {})) keepToken(id, t);
    const e = game.encounter || {};
    V.groups = JSON.parse(JSON.stringify(e.groups || {}));
    V.fight = e.combat && e.combat.combatants ? { round: e.round, turn: e.turn, activeId: e.combat.activeId,
      combatants: e.combat.combatants.map(x => ({ tokenId: String(x.tokenId), initiative: x.initiative, initiativeBonus: x.initiativeBonus, shown: num(x.initiative) })) } : null;
  }

  // The VTT's order, its own comparison (compareEntities): higher initiative first, then the higher bonus, then
  // monsters before the rest, then by name; whose turn it is stays theirs (its turn number follows them)
  const before = (a, b) => {
    const name = x => (V.tokens[x.tokenId] || {}).name || '', monster = x => (V.tokens[x.tokenId] || {}).type === 'MONSTER';
    return a.initiative !== b.initiative ? (b.initiative ?? 0) - (a.initiative ?? 0)
      : a.initiativeBonus !== b.initiativeBonus ? (b.initiativeBonus ?? 0) - (a.initiativeBonus ?? 0)
      : monster(a) && !monster(b) ? -1 : !monster(a) && monster(b) ? 1 : name(a) !== name(b) ? name(a).localeCompare(name(b)) : 0;
  };
  function sort() {
    const f = V.fight;
    if (!f) return;
    f.combatants.sort(before);
    const i = f.combatants.findIndex(x => x.tokenId === f.activeId);
    if (i >= 0) f.turn = i + 1;
  }
  const entryOf = tokenId => {  // the group entry a token is in: {group, key, entry}
    for (const [group, entries] of Object.entries(V.groups)) for (const [key, entry] of Object.entries(entries || {}))
      if ((entry.tokenIds || []).map(String).includes(String(tokenId))) return { group, key, entry };
    return null;
  };
  function outOfGroups(id) {  // out of every group it's in (an entry left empty goes, and a group left empty)
    for (const g of Object.keys(V.groups)) {
      const entries = V.groups[g] || {};
      for (const [k, e] of Object.entries(entries)) { e.tokenIds = (e.tokenIds || []).filter(t => String(t) !== id); if (!e.tokenIds.length) delete entries[k]; }
      if (!Object.keys(entries).length) delete V.groups[g];
    }
  }
  function removeFromFight(tokenId) {  // as the VTT does: whose turn moves on if it was theirs, and it leaves its group
    const f = V.fight;
    if (!f) return;
    const n = f.combatants.findIndex(x => x.tokenId === tokenId);
    if (n < 0) return;
    const active = f.combatants.findIndex(x => x.tokenId === f.activeId);
    if (n < active) f.turn -= 1;
    if (f.activeId === tokenId) {
      if (n === f.combatants.length - 1) { f.round += 1; f.turn = 1; f.activeId = f.combatants[0].tokenId; } else f.activeId = f.combatants[n + 1].tokenId;
    }
    f.combatants.splice(n, 1);
    outOfGroups(tokenId);
  }
  function emptied() {  // the VTT's resetEncounterIfEmpty: no one left in the fight, or no fight and no one waiting
    if (V.fight ? !V.fight.combatants.length : !Object.keys(V.groups).length) { V.fight = null; V.groups = {}; }
  }
  function deleted(id) {  // a token taken off the map leaves the fight, or the groups it waited in
    if (id === null || id === undefined || typeof id === 'object') return;
    id = String(id);
    delete V.tokens[id];
    if (V.fight && V.fight.combatants.some(x => x.tokenId === id)) removeFromFight(id);
    else outOfGroups(id);
    emptied();
  }
  // Someone added from the map waits in a group (mid-fight, "Pending") until added to combat (`toCombat`), as the VTT's
  // addToEncounter does: a character, or a token the DM named, under its token's id; any other (a monster, a creature
  // like a Homunculus or a familiar) under its creature's id, with the others of its kind
  const home = type => (type === 'MONSTER' ? 'Enemy' : 'Party Member');
  const groupHolding = (type, id) => Object.keys(V.groups).find(g => Object.values(V.groups[g] || {}).some(e => (e.tokenIds || []).includes(id))) || home(type);
  function addToEncounter(ids, toCombat) {
    const f = V.fight;
    for (const id of ids.map(String)) {
      const t = V.tokens[id] || {}, ent = String(t.entityId);
      const group = f && f.round ? (toCombat ? home(t.type) : 'Pending') : groupHolding(t.type, id);
      if (t.displayName || t.type === 'CHARACTER' || toCombat) {
        const own = !!t.displayName || !!((V.groups[toCombat ? 'Pending' : group] || {})[id] || {}).ungrouped;
        const key = keyOf(t.type, id, group, ent, own);
        const waited = (V.groups.Pending || {})[key] || {};
        if (toCombat) f.combatants.push(fighter(id, waited.initiative, waited.initiativeBonus));
        else V.groups[group] = { ...V.groups[group], [id]: { tokenIds: [id], initiative: null, initiativeBonus: null } };
      } else {
        const e = (V.groups[group] || {})[ent] || {}, held = e.tokenIds || [];
        if (held.includes(id)) continue;
        V.groups[group] = { ...V.groups[group], [ent]: { tokenIds: [...held, id], initiative: e.initiative || null, initiativeBonus: null } };
      }
    }
    if (toCombat) sort();
  }

  // A token the DM names (or un-names) moves in its group as the VTT's TOKEN_SET_DISPLAY_NAME moves it: named, under its
  // own id, with the number its creature's entry had; un-named before Start Combat, back under its creature's key
  const isTokenId = k => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(k));  // (uuid's validate)
  const keyOf = (type, id, group, ent, own) => (type === 'CHARACTER' || own ? id : group === 'Pending' || group === home(type) ? ent : `${ent}_${home(type)}`);
  function named(id, name) {
    const t = V.tokens[id];
    if (!t) return;
    const ent = String(t.entityId), g = groupHolding(t.type, id), entries = V.groups[g];
    const key = keyOf(t.type, id, g, ent, !!(entries && entries[id]) || !!t.displayName), e = entries && entries[key];
    if (e && (e.tokenIds || []).includes(id) && (!isTokenId(key) || name === null)) {
      if (name === null) {
        if (!(V.fight && V.fight.round) && !(entries[id] || {}).ungrouped) {
          const back = keyOf(t.type, id, g, ent, false), had = !!entries[back], from = entries[had ? back : id] || {};
          V.groups[g] = { ...entries, [back]: { tokenIds: [...((entries[back] || {}).tokenIds || []), id], initiative: from.initiative || null, initiativeBonus: from.initiativeBonus || null } };
          delete V.groups[g][id];
        }
      } else {
        V.groups[g] = { ...entries, [id]: { tokenIds: [id], initiative: e.initiative || null, initiativeBonus: e.initiativeBonus || null } };
        const rest = e.tokenIds.filter(x => x !== id);
        if (rest.length) V.groups[g][key].tokenIds = rest; else delete V.groups[g][key];
      }
    }
    t.displayName = name;
  }

  function apply(a) {
    const f = V.fight, p = a.payload;
    switch (a.type) {
      case 'INCREMENT_COMBAT_TURN':
        if (!f || !f.combatants.length) return true;
        if (f.turn >= f.combatants.length) { f.round += 1; f.turn = 1; } else f.turn += 1;
        f.activeId = f.combatants[f.turn - 1].tokenId; return true;
      case 'DECREMENT_COMBAT_TURN':
        if (!f || !f.combatants.length) return true;
        if (f.turn <= 1) { f.round -= 1; f.turn = f.combatants.length; } else f.turn -= 1;
        f.activeId = f.combatants[f.turn - 1].tokenId; return true;
      case 'END_COMBAT': V.fight = null; V.groups = {}; return true;  // (the sidebar starts again from Add all tokens)
      case 'CLEAR_ENCOUNTER': V.fight = null; V.groups = {}; return true;
      case 'START_COMBAT': {  // everyone in the groups, in the groups' order, then sorted
        const combatants = [];
        for (const entries of Object.values(V.groups)) for (const e of Object.values(entries || {}))
          for (const t of e.tokenIds || []) combatants.push(fighter(t, e.initiative, e.initiativeBonus));
        if (!combatants.length) return true;
        combatants.sort(before);
        V.fight = { round: 1, turn: 1, activeId: combatants[0].tokenId, combatants }; return true;
      }
      case 'ADD_TO_ENCOUNTER': if (Array.isArray(p)) addToEncounter(p, false); return true;
      case 'ADD_TO_COMBAT':  // the waiting ones join the order, with the initiative set for them
        if (!f || !Array.isArray(p)) return true;
        addToEncounter(p, true);
        delete V.groups.Pending; return true;
      case 'UPDATE_INITIATIVE': {
        if (!Array.isArray(p)) return true;
        let moved = false;
        for (const x of p) {
          const e = V.groups[x.group] && V.groups[x.group][x.key];
          if (e) e.initiative = x.initiative;
          if (!f || x.initiative === null || x.syncCombatants === false) continue;
          const ids = new Set(((e && e.tokenIds) || [x.key]).map(String));
          f.combatants.forEach(c => { if (ids.has(c.tokenId)) { c.initiative = x.initiative; c.shown = num(x.initiative); moved = true; } });
        }
        if (moved) sort();
        return true;
      }
      case 'UPDATE_INITIATIVE_BONUS':
        if (Array.isArray(p)) for (const x of p) { const e = V.groups[x.group] && V.groups[x.group][x.key]; if (e) e.initiativeBonus = x.initiativeBonus; }
        return true;
      case 'REMOVE_FROM_ENCOUNTER': {
        if (!p) return true;
        const key = String(p.entityKey);
        if (f && f.combatants.some(x => x.tokenId === key)) removeFromFight(key);
        else if (V.groups[p.group]) { delete V.groups[p.group][key]; if (!Object.keys(V.groups[p.group]).length) delete V.groups[p.group]; }
        emptied(); return true;
      }
      case 'UNGROUP_ENCOUNTER_ENTITY': {
        const g = p && V.groups[p.group], e = g && g[p.entityKey];
        if (!e) return true;
        for (const t of e.tokenIds) g[t] = { tokenIds: [t], initiative: e.initiative || null, initiativeBonus: e.initiativeBonus || null, ungrouped: true };
        delete g[p.entityKey]; return true;
      }
      case 'SET_ENCOUNTER_GROUP': {
        const from = p && V.groups[p.currentGroup], e = from && from[p.entityKey];
        if (!e) return true;
        const to = V.groups[p.newGroup] || (V.groups[p.newGroup] = {}), key = String(p.entityKey).split('_')[0];
        to[key] = { ...e, tokenIds: [...((to[key] && to[key].tokenIds) || []), ...e.tokenIds] };
        delete from[p.entityKey]; if (!Object.keys(from).length) delete V.groups[p.currentGroup]; return true;
      }
      case 'TOKEN_ADD': if (p && p.id) keepToken(String(p.id), p); return true;
      case 'TOKEN_SET_DISPLAY_NAME': if (p && p.id) named(String(p.id), p.displayName === undefined ? null : p.displayName); return true;
      case 'PASTE_CLIPBOARD': {  // tokens copied and pasted on the map: each new id with the copied token's own details
        const items = (p && p.clipboardItems) || [], ids = (p && p.newItemIds) || [];
        items.forEach((x, i) => { if (x && x.type === 'token' && x.data && ids[i] && !V.tokens[ids[i]]) keepToken(String(ids[i]), { ...x.data, displayName: x.data.displayName ?? null }); });
        return true;
      }
      case 'TOKEN_DELETE': deleted(p); return true;  // (its id)
      case 'MULTI_SELECT_DELETE': if (Array.isArray(p)) p.forEach(deleted); return true;  // (map items' ids, tokens among them)
    }
    if (/^TOKEN_/.test(a.type || '')) {  // a token changed on the map: its name, its hiding
      if (p && p.id) keepToken(String(p.id), p);
      return true;
    }
    return false;
  }
  // This page's game connection and who it is to the game server (its CONNECT message's clientId): an initiative number
  // askdnd hands it goes out as this page's own (a made-up client id is ignored, Nov 4)
  const own = ws => {
    const send = ws.send;
    ws.send = function (d) {
      if (typeof d === 'string' && d[0] === '{') {
        try {
          const j = JSON.parse(d), meta = j.meta || {};
          if (j.type === 'CONNECT' && meta.clientId) { V.ws = ws; V.client = meta.clientId; }
          if (meta.clientId === V.client && meta.clientActionIndex > (V.n || 0)) V.n = meta.clientActionIndex;
        } catch (err) { /* not one of the game's messages */ }
      }
      return send.apply(this, arguments);
    };
  };
  window.addEventListener('message', e => {
    if (e.source !== window || !e.data || e.data.askdndBridge !== 'to-vtt' || e.data.type !== 'set' || !Array.isArray(e.data.sets)) return;
    if (!V.ws || V.ws.readyState !== 1 || !V.client) return;
    for (const x of e.data.sets.slice(0, 20)) {
      if (!x || typeof x.group !== 'string' || typeof x.key !== 'string' || typeof x.initiative !== 'number' || !isFinite(x.initiative)) continue;
      V.n = (V.n || 0) + 1;
      V.ws.send(JSON.stringify({ type: 'UPDATE_INITIATIVE', meta: { source: 'CLIENT', clientNow: Date.now(), clientActionIndex: V.n, clientId: V.client },
                                 payload: [{ group: x.group, key: x.key, initiative: x.initiative }] }));
    }
  });
  const listen = ws => {
    if (!String(ws.url).includes('games.dndbeyond.com')) return;
    own(ws);
    ws.addEventListener('message', e => {
      if (typeof e.data !== 'string' || e.data[0] !== '{') return;
      let a;
      try { a = JSON.parse(e.data); } catch (err) { return; }
      if (a.type === 'SYNC' && a.payload && a.payload.game) { fromGame(a.payload.game); tell(); return; }
      if (!FIGHT.test(a.type || '')) return;
      try {
        if (!apply(a)) V.log.push(a.type);  // (one askdnd doesn't know: the next SYNC puts it right)
      } catch (err) { V.log.push(a.type + ': ' + err.message); }
      if (V.log.length > 50) V.log.shift();
      tell();
    });
  };
  window.WebSocket = new Proxy(WebSocket, { construct(t, args, nt) { const ws = Reflect.construct(t, args, nt); listen(ws); return ws; } });
})();
