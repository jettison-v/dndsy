# askdnd bridge

askdnd's panel beside your own D&D Beyond sheet. It hears the sheet's changes the moment they save, and makes
askdnd's changes there, as you; askdnd counts a change only once it has read it back from D&D Beyond
(app/ddb_bridge.py; docs/mockups/ddb-overlay.html; the requests are listed in app/ddb_fields.py). It covers what a
player changes in play:
- hit points and temporary hit points, Death Saving Throws, Heroic Inspiration, conditions and Exhaustion, Hit Dice
  (D&D Beyond takes those only as a Short Rest);
- spell slots, Pact Magic slots, limited uses;
- an item's count, equipped, attuned, charges, coins (absolute amounts, never the sheet's +/− deltas), adding another
  of an item, removing one, moving it into or out of a container;
- rolls made on the sheet come into Table rolls marked "on D&D Beyond"; and the player's askdnd rolls go into D&D
  Beyond's game log from their open sheet (0.9.3, app/gamelog.py), as askdnd's own: source "askdnd" and ⓐ after the
  character's name, never passed off as D&D Beyond's;
- initiative numbers in D&D Beyond's VTT (0.12.0, app/initiative.py): on the DM's open VTT page only, the numbers
  askdnd hands it (a familiar's roll, a Homunculus right after its master, the DM's drag), each as the VTT's own
  UPDATE_INITIATIVE on the page's game connection; and before Start Combat it tells askdnd who's waiting.
Left out: experience points, custom names and custom items. Prepared spells come with casting (roadmap Phase 2).

The moment D&D Beyond answers askdnd's writes as saved, the sheet tells askdnd (0.15.0), and the change's ↻ mark in
askdnd clears then, about a second; the sheet still reads the character back right after, and that read decides it.

Each read the sheet makes for askdnd says how long ago it was made (0.15.1), so askdnd dates it then, not when it
arrives, and never keeps one older than its copy; a save's read waits while askdnd's own change is being written here.
The sheet asking D&D Beyond which features are on (its `featureflag` POST, as it opens) isn't heard as a save.

On the VTT page the fight's order follows the VTT's own rules to the letter (0.15.2, issue 414): a creature without a
name of its own (a Homunculus, a familiar) is filed under its creature's id as the VTT files it, so numbers set for it
are heard, and Start Combat sorts with the VTT's own comparison and numbers (none counts as 0), so Next Turn lands on
the same one askdnd shows.

After askdnd changes the character, every open copy of the sheet shows D&D Beyond's numbers in place, through the
sheet's own store (no reload, no request but the read the sheet makes when it opens); only if D&D Beyond's page has
changed so that doesn't work does the sheet reload.

Where it works: on askdnd's own sites (beta.askdnd.ai, askdnd.ai) and, from this folder, askdnd on your own
computer (http://localhost:8000); on the characters of a campaign that has the bridge switched on (Manage › Settings ›
Virtual tabletop › D&D Beyond bridge; a test campaign always has it), never on a test copy (it shares a real
character's sheet). askdnd itself runs it only where `DDB_BRIDGE=1` (beta and your own computer).

The table adds it from the Chrome Web Store (unlisted: the link is in app/config.py `BRIDGE_EXTENSION_URL` and Help ›
FAQ). For working on it, load this folder instead:
1. chrome://extensions, switch on **Developer mode** (top right).
2. **Load unpacked**, and pick this folder (`extension/askdnd-bridge`). Remove the store's copy first, or the two
   both answer.
3. Sign in to askdnd (beta, or http://localhost:8000) and to D&D Beyond, in the same Chrome. Opening any askdnd page
   connects the extension to that askdnd (it gets its own key, so it works even when Chrome blocks third-party
   cookies); after askdnd restarts, or to switch between beta and your computer, open an askdnd page there again.
4. Open your character's D&D Beyond sheet: the askdnd panel slides in on the left (the red **askdnd** tab brings it
   back). It only shows: no buttons sit over D&D Beyond's own. Make changes in askdnd (its own tab is
   `/characters/<id>/bridge`) or on the sheet itself.

What it may do: only the D&D Beyond requests in the list (ddb-page.js `WRITES`, the same as askdnd's), only for the
sheet that's open, only for a change someone made. It stores nothing; D&D Beyond gives the sheet a 5-minute token from your own sign-in. Unofficial: D&D Beyond
offers no way for other tools to change a sheet, so a change on their side can break it. When it does, askdnd shows
"Not on D&D Beyond yet", never a wrong number.

It's awake whenever someone is using it, with no switch: opening or using an askdnd page or a D&D Beyond sheet keeps
it on for 30 more minutes, and Game Mode keeps it on for the whole game (6 hours, with a warning and Keep going). A
change saved on a D&D Beyond sheet is always recorded. Asleep, only its background check of D&D Beyond (every 30
seconds) stops; the corner badge says "asleep". Admins change the timers on Manage › askdnd › D&D Beyond bridge.

After D&D Beyond changes its sheet, an admin runs Manage › askdnd › D&D Beyond bridge › **Check everything**: every
kind of change the test character can take, out and back, each confirmed.

After changing these files, reload the extension (chrome://extensions, the ↻ on askdnd bridge) and then reload any open
D&D Beyond sheet: a sheet opened before the reload can't take changes (askdnd tries another copy of the sheet, and
after 3 tries lists the change to make by hand).

## Publishing to the Chrome Web Store

1. Raise `version` in manifest.json (the store refuses a version it already has), then
   `uv run python -m scripts.build_extension`: it writes `private/extension/askdnd-bridge-<version>.zip`, this folder
   without localhost.
2. On the developer dashboard (https://chrome.google.com/webstore/devconsole), the item › **Package** › **Upload new
   package**, pick the zip, then **Submit for review**. The table's Chrome updates it on its own once it's approved.

The listing (first upload: **+ New item**, then fill in each tab with these):
- **Store listing.** Name: askdnd bridge. Summary (the manifest's description, 132 characters at most): "Keeps your
  D&D Beyond sheet and askdnd in step, both ways, and hears the turns of a fight in D&D Beyond's VTT." Description:
  the first paragraph of this file, then "For the
  players of a campaign on askdnd that uses it. Not affiliated with Wizards of the Coast or D&D Beyond." Category:
  Tools. Language: English. Icon: icons/icon-128.png. Screenshot: private/extension/listing-screenshot.png (1280×800).
- **Privacy.** Single purpose: "Keep a player's D&D Beyond play and askdnd, their table's companion app, in step: the
  same numbers on their sheet, their rolls in both, and the turn a fight is on." Permissions: *storage*, its key to
  askdnd until Chrome closes; *alarms*, a check every 30 seconds while someone is using askdnd or a sheet; *host
  permission dndbeyond.com*, to hear the player's sheet save and make askdnd's changes there with the sheet's own
  requests, to put the player's askdnd rolls into their game's Game Log (marked as askdnd's), and on D&D Beyond's VTT
  to listen to the fight's order and turns and, on the DM's page only, to set the initiative numbers rolled or
  dragged in askdnd (0.12.0; nothing else in the VTT); *host permission askdnd.ai and
  beta.askdnd.ai*, to talk to askdnd. Remote code: No. Data: website content (the character sheet's numbers and rolls,
  and a fight's order: names, initiative, whose turn), sent to askdnd only; not sold, not used for anything else, not
  used for credit. Privacy policy: https://beta.askdnd.ai/help?tab=about#bridge-privacy
- **Distribution.** Visibility: **Unlisted**. Regions: all.

The icon in Chrome opens `popup.html`: your sheet, your character in askdnd and the table, from `/bridge/links`.
