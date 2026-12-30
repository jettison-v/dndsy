"""Real fights on the real D&D Beyond: named runs on the Mac Mini's test seats (docs/testing-setup.md).

On the Mini, never on GitHub: `.venv/bin/python real_table.py [run …]` after `real_table_seats.sh open` (every run when
none is named), and every night at 4:00 through real_table_nightly.sh, which adds `--sentry` (a miss goes to Sentry).
A run that misses is tried once more on tidied sheets (`--once`: not); passing then, its first misses are reported as
passed only on a second try, not as misses. Each night's checks are added to logs/results.jsonl (scripts/live_results.py).
`--after-deploy=<version>` is the quick check real_table_after_deploy.sh runs when beta's version changes (its own
Sentry issue). `--via-dm` runs the same changes with each player's sheet closed and only the DM's seat on a D&D Beyond page (the
campaign page), so the DM's browser makes them (Brett, 2026-11-04: Manage › askdnd › D&D Beyond bridge's table of what
each connection can change); every run that changes a sheet takes part, read back from the DM's page.
Each run does what a person would do, then says what happened and what it expected, and puts back what it changed;
part 1 starts by checking the test sheets are clean. It only ever touches the test seats in VTT test on beta: Brett's
primary account is not a seat here, and it never signs in to anything.
"""

import json
import re
import sys
import time
from html import unescape

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

SITE = "https://askdnd.ai"  # (askdnd.ai since Dec 4, Roadmap item 54: beta.askdnd.ai retires)
BETA = f"{SITE}/c/vtt-test"  # (the test campaign's pages; the name kept from before)
SEATS = {"dm": 9231, "player2": 9232, "player3": 9233, "player4": 9234}
SHEETS = {"player2": 172986165, "player3": 172992073, "player4": 173148163}  # Cathartic, the new Vi and Levi; never the first Vi or Spurt
CAMPAIGN = "https://www.dndbeyond.com/campaigns/8224496"  # (VTT test on D&D Beyond: the DM's page for --via-dm)

# How long a change may take to show in D&D Beyond's own record. Usually a few seconds; now and then much longer (Nov 2:
# up to a minute, while D&D Beyond served an older copy for a moment), and a pass past 10 seconds is said as slow.
STEADY = 4  # reads in a row that must agree before a sheet counts as back as it was (Table.back)
SLOW = 60
# How long one try of a run, and one part (part 1, or through the DM), may take before it's stopped (review of PR 638,
# Dec 8): a night where much is broken must still end before GitHub's 16:00 UTC drift timer. A normal night's part
# takes 20 to 35 minutes and its longest run 2 to 4. The seats' lock (logs/.seats-busy, dropped by the other script
# after 2 hours untouched) is touched before each run (`hold_seats`), so it goes stale only when nothing runs.
RUN_BUDGET = 8 * 60
PART_BUDGET = 60 * 60
SEATS_BUSY = "logs/.seats-busy"


def hold_seats() -> None:
    """The seats' lock marked as in use now, when a script holds it (real_table_nightly.sh, real_table_after_deploy.sh
    drop one untouched for 2 hours as left by a run that died)."""
    import os

    if os.path.isdir(SEATS_BUSY):
        os.utime(SEATS_BUSY)


class Stop(RuntimeError):
    """A run stopped by the live test itself: out of its time, or its windows not answering (`offered`)."""


class Seats(dict):
    """Each seat's Chrome, reached the first time a run needs it."""

    def __init__(self, p):
        super().__init__()
        self.p = p

    def __missing__(self, seat: str):
        self[seat] = self.p.chromium.connect_over_cdp(f"http://127.0.0.1:{SEATS[seat]}").contexts[0]
        return self[seat]


class Remote:
    """A seat's sheet while it's closed (--via-dm): read and tidied from the DM's D&D Beyond page, whose browser makes
    askdnd's changes on it. Only what runs do with a sheet that isn't looking at it: its url (which sheet), evaluate and
    waiting (`record_of` waits before it asks again)."""

    def __init__(self, page: Page, ddb_id: int):
        self.page, self.url = page, f"https://www.dndbeyond.com/characters/{ddb_id}"

    def evaluate(self, *args):
        return self.page.evaluate(*args)

    def wait_for_timeout(self, ms: float) -> None:
        self.page.wait_for_timeout(ms)


class Table:
    def __init__(self, p, via_dm: bool = False):
        self.contexts = Seats(p)
        self.results: list[tuple[bool | None, str]] = []  # (True passed, False missed, None passed only on a second try)
        self.checks: list[dict] = []  # every check with its run and how long it took: the night's line in logs/results.jsonl
        self.run = ""
        self.last: Page | None = None
        self.via_dm = via_dm
        self.found: dict[str, dict] = {}  # each seat's sheet as part 1 found it: what a run puts back, on its second try too
        self.opened: set[tuple[str, int]] = set()  # the other sheets (a twin) this run opened: tidied after it (`attempt`)
        self.until = float("inf")  # when the run's try must stop (`attempt`, RUN_BUDGET)
        self.offer_misses = 0  # `offered` misses in a row in this try
        self.left: dict[int, tuple[list[int], str]] = {}  # a twin's own masteries still to put back, and the weapon in one's place (`mastery`)
        self.tried_once: list[str] = []  # the runs that missed with no second try (`run_part`)

    def in_time(self) -> None:
        """Stops the run once its try is over RUN_BUDGET (a check or a window's look asks)."""
        if time.time() > self.until:
            raise Stop(f"over its {RUN_BUDGET // 60} minutes")

    def page(self, seat: str, url: str) -> Page:
        page = next((x for x in self.contexts[seat].pages if x.url.startswith(url)), None) or self.contexts[seat].new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.last = page  # (what a run that stops was looking at)
        return page

    def sheet(self, seat: str, frames: list[str] | None = None, ddb: int | None = None) -> Page:
        """A seat's sheet (or `ddb`, another character on its account: the twins); `frames` collects what passes on its
        connections, so a run can see the Game Log itself. With --via-dm, the sheet closed everywhere and the DM's D&D
        Beyond page standing in for it (`Remote`)."""
        if ddb and ddb != SHEETS.get(seat):
            self.opened.add((seat, ddb))
        ddb = ddb or SHEETS[seat]
        url = f"https://www.dndbeyond.com/characters/{ddb}"
        if self.via_dm:
            for ctx in [self.contexts[x] for x in SEATS]:
                for x in [x for x in ctx.pages if "dndbeyond.com/characters/" in x.url]:
                    x.close()
            return Remote(self.page("dm", CAMPAIGN), ddb)
        page = next((x for x in self.contexts[seat].pages if x.url.startswith(url)), None) or self.contexts[seat].new_page()
        if frames is not None:
            def listen(ws):
                ws.on("framesent", lambda text: frames.append(str(text)))
                ws.on("framereceived", lambda text: frames.append(str(text)))
            page.on("websocket", listen)
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        return page

    def battle_of(self, seat: str, name: str) -> Page:
        """Another character the seat's account plays (a twin), found by its name in the menu bar's Party list, on Battle."""
        home = self.page(seat, f"{BETA}/party")
        cid = home.evaluate("""n => { const a = [...document.querySelectorAll('a[href^="/characters/"]')].find(x => x.textContent.includes(n));
                                      return a && a.getAttribute('href').match(/\\d+/)[0]; }""", name)
        if not cid:
            raise RuntimeError(f"{name} isn't on Party for {seat}'s account (is it in VTT test, played by it?)")
        return self._battle(seat, cid)

    def _battle(self, seat: str, cid: str) -> Page:
        """A character's Battle, with the seat's other characters' pages closed: each open page asks askdnd for its pill
        whenever anyone changes, and the twins' runs left twelve open (Nov 8: three times the night's requests)."""
        page = self.page(seat, f"{SITE}/characters/{cid}/battle")
        for x in [x for x in self.contexts[seat].pages if x is not page and re.search(r"askdnd\.ai/characters/\d+(/|$)", x.url)]:
            x.close()
        page.wait_for_selector(save("Dex"), timeout=20000)
        return page

    def battle(self, seat: str) -> Page:
        """The seat's own character on Battle, reached from the menu bar like a person would."""
        home = self.page(seat, f"{BETA}/party")
        cid = home.evaluate("document.querySelector('header a[href^=\"/characters/\"], nav a[href^=\"/characters/\"]').getAttribute('href').match(/\\d+/)[0]")
        return self._battle(seat, cid)

    def expect(self, what: str, check, seconds: float = 20) -> bool:
        """Waits for `check()` to be true, like a person watching the page; a miss is a result, not a crash."""
        self.in_time()
        page = next(iter(self.contexts.values())).pages[0]  # (waiting on a page, so what pages hear keeps arriving)
        start = time.time()
        while True:  # (on the clock: one look can be several reads of the sheet)
            _checking[0] = True
            try:
                if check():
                    took = time.time() - start
                    self.note(True, what, took)
                    print("PASS", what, f"(slow: {took:.0f} seconds)" if took > 10 else "", flush=True)
                    return True
            except Exception:
                pass
            finally:
                _checking[0] = False
            if time.time() - start >= seconds:
                break
            page.wait_for_timeout(500)
        self.note(False, what, time.time() - start)
        print("FAIL", what, flush=True)
        return False

    def back(self, what: str, check, seconds: float = 20) -> bool:
        """`expect`, for a sheet that's as it was before a change: D&D Beyond's copy from before the change says so too,
        under the same date while a change waits for its own (Dec 24), so it counts once STEADY reads in a row agree."""
        return self.expect(what, lambda: all(check() for _ in range(STEADY)), seconds)

    def note(self, ok: bool, what: str, seconds: float | None = None) -> None:
        """One result: kept for the summary and Sentry, and for the history (scripts/live_results.py)."""
        self.results.append((ok, f"{self.run}: {what}" if self.run else what))
        self.checks.append({"run": self.run, "what": what, "ok": ok, "seconds": None if seconds is None else round(seconds, 1)})


def pill(page: Page) -> str:
    return " ".join(page.locator("#live-pill").inner_text(timeout=3000).split())


def tone(page: Page) -> str:
    """The Live pill's colour, which says how the sheet is reached whatever its words (Nov 13: connected is the dot
    alone): "step" its own sheet, "via" through the DM's browser, "bad" can't while the table plays, "" no one."""
    classes = (page.locator("#live-pill").get_attribute("class", timeout=3000) or "").split()
    return next((c for c in ("step", "via", "bad", "warn") if c in classes), "")


def reached(t: Table, page: Page) -> bool:
    """askdnd's page says the sheet can be reached: its own sheet (Connected), or through the DM with --via-dm."""
    return tone(page) == ("via" if t.via_dm else "step")


def connects(t: Table, *pages: Page) -> None:
    """The run's sheets can be reached the way this pass means. Through the DM, a miss means a sheet is open in some
    other browser (Nov 4: Brett testing on his MacBook), which then makes the changes: the run stops there rather than
    passing changes the DM's browser didn't make."""
    what = "both sheets connect" if len(pages) > 1 else "the sheet connects"
    if not t.expect(what, lambda: all(reached(t, x) for x in pages), 40) and t.via_dm:
        raise RuntimeError("not through the DM: the pill says " + " / ".join(repr(pill(x)) for x in pages)
                           + " (a sheet open in another browser makes the changes; close it and run again)")


def save(ability: str) -> str:
    return f'[data-roll=save][data-label="{ability} save"]:visible >> nth=0'


def askdnd_rolls(frames: list[str]) -> int:
    """How many of askdnd's own rolls have passed on these connections."""
    return sum('"source":"askdnd"' in f.replace(" ", "") for f in frames)


def roll(page: Page, ability: str) -> str:
    """Reads what the roll window says about the Game Log before rolling, then rolls a save straight away."""
    page.click(save(ability))
    page.wait_for_timeout(800)
    note = " ".join(page.locator(".roll-win").first.inner_text(timeout=4000).split())
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    page.click(save(ability), modifiers=["Shift"])
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    return note


def game_log(t: Table, seat: str = "player2", other: str = "player3") -> None:
    """A roll in askdnd reaches D&D Beyond's Game Log while your sheet is open, and says why not once it's closed."""
    mine, theirs = [], []
    sheet = t.sheet(seat, mine)
    t.sheet(other, theirs)
    page = t.battle(seat)
    watching = t.page("dm", f"{BETA}/party")
    t.expect("the sheet connects before rolling", lambda: tone(page) == "step", 40)
    page.wait_for_timeout(3000)
    note = roll(page, "Dex")
    print("  roll window:", note[-110:], flush=True)
    t.expect("the roll window says it goes to the Game Log", lambda: "Also goes to D&D Beyond's Game Log" in note, 1)
    t.expect("the DM sees the roll in Table rolls", lambda: "Dex save" in watching.locator("#roll-log > li").first.text_content(), 15)
    t.expect("the roll leaves on the sheet's own connection", lambda: askdnd_rolls(mine) > 0, 15)
    t.expect("another player's sheet hears it", lambda: askdnd_rolls(theirs) > 0, 15)
    heard = askdnd_rolls(theirs)
    print("  frames:", askdnd_rolls(mine), heard, "| sheet tabs open:", sum(f"/{SHEETS[seat]}" in x.url for x in t.contexts[seat].pages), flush=True)
    sheet.close()
    t.expect("the pill says the sheet closed", lambda: tone(page) != "step", 15)
    note = roll(page, "Wis")
    print("  roll window:", note[-110:], flush=True)
    t.expect("the roll window says the sheet isn't open", lambda: "your sheet isn't open" in note, 1)
    t.expect("the DM still sees the roll", lambda: "Wis save" in watching.locator("#roll-log > li").first.text_content(), 15)
    page.wait_for_timeout(4000)
    t.expect("nothing reaches the Game Log with the sheet closed", lambda: askdnd_rolls(theirs) == heard, 1)
    t.sheet(seat)


def closed_sheet(t: Table, seat: str = "player2") -> None:
    """Open your sheet and the pill says connected; close it and every open page of yours says so at once."""
    askdnd = t.page(seat, f"{BETA}/party")
    sheet = t.sheet(seat)
    t.expect("an open sheet connects the pill", lambda: tone(askdnd) == "step", 40)
    print("  pill:", pill(askdnd), flush=True)
    sheet.close()
    t.expect("closing the sheet changes the pill at once", lambda: tone(askdnd) != "step", 15)
    print("  pill:", pill(askdnd), flush=True)
    sheet = t.sheet(seat)
    t.expect("opening it again connects the pill", lambda: tone(askdnd) == "step", 40)


def close_after_roll(t: Table, seat: str = "player2", times: int = 5) -> None:
    """A sheet closed right after a roll: the pill follows every time, not only when the timing is kind."""
    page = t.battle(seat)
    for n in range(times):
        sheet = t.sheet(seat)
        t.expect(f"{n + 1}: the sheet connects", lambda: tone(page) == "step", 40)
        page.wait_for_timeout(2000 + 3000 * n)  # (a different moment against the extension's 30-second tick each time)
        page.click(save("Dex"), modifiers=["Shift"])
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")
        sheet.close()
        t.expect(f"{n + 1}: the pill follows the closed sheet", lambda: tone(page) != "step", 10)
        for s in range(40):
            if tone(page) != "step":
                print(f"  pill changed within {10 + s} seconds", flush=True)
                break
            page.wait_for_timeout(1000)


def hp(page: Page) -> int:
    return int(page.locator('[data-panel-url$="/vital/hp"] b').first.inner_text(timeout=3000))


def change_hp(page: Page, mode: int, amount: int) -> None:
    """Hit points' panel, then Damage or Heal in the window, as a player does it."""
    page.locator('[data-panel-url$="/vital/hp"]').first.click()
    page.locator(".hp-open button").nth(mode).click(timeout=8000)
    page.locator('.peek.open .hp-form input[name="amount"]').first.fill(str(amount), timeout=8000)
    page.locator('.peek.open .hp-form input[name="amount"]').first.press("Tab")
    page.wait_for_timeout(800)
    page.locator('.peek.open .hp-form button[type="submit"]:not([disabled])').first.click(timeout=10000)  # (once its working has caught up)
    page.wait_for_timeout(800)
    page.keyboard.press("Escape")


def settled(page: Page) -> bool:
    return page.locator('[data-panel-url$="/vital/hp"][data-sync]').count() == 0


def on_sheet_hp(sheet, n: int, down: int) -> bool:
    """The sheet shows n Hit Points (`down` taken): on its own page as a person sees it, or (--via-dm) in D&D Beyond's
    record, which keeps what's taken."""
    if isinstance(sheet, Remote):
        return record(sheet)["removedHitPoints"] == down
    return str(n) in sheet.locator("[class*=hitPointsBox]").first.inner_text(timeout=2000)


CONDITION_IDS = {"Poisoned": 11, "Prone": 12, "Blinded": 1}


def on_sheet_condition(sheet, name: str) -> bool:
    if isinstance(sheet, Remote):
        return any(c.get("id") == CONDITION_IDS[name] for c in record(sheet).get("conditions") or [])
    return name in sheet.locator(".ct-conditions-summary").first.inner_text(timeout=3000)


def hit_points(t: Table, seat: str = "player2") -> None:
    """Damage made in askdnd lands on the real sheet and comes back confirmed; healing puts it back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    start, down = hp(page), record(sheet)["removedHitPoints"]
    print("  hit points:", start, flush=True)
    change_hp(page, 0, 1)
    t.expect("the tile shows 1 less at once", lambda: hp(page) == start - 1, 10)
    t.expect("D&D Beyond confirms it", lambda: settled(page), SLOW)
    t.expect("the real sheet shows it", lambda: on_sheet_hp(sheet, start - 1, down + 1), SLOW)
    page.wait_for_timeout(1000)
    change_hp(page, 1, 1)
    t.expect("healing puts it back", lambda: hp(page) == start, 10)
    t.expect("D&D Beyond confirms the healing", lambda: settled(page), SLOW)
    t.expect("the real sheet shows it back", lambda: on_sheet_hp(sheet, start, down), SLOW)


# What a page counts as a roll arriving for it: its dice thrown, or a corner card where dice can't play
WATCH_ARRIVALS = """() => { if (window.__arrivals) { window.__arrivals.n = 0; window.__arrivals.what = []; return; }
  window.__arrivals = { n: 0, what: [] }; const t = window.askdndThrowing.throwing;
  window.askdndThrowing.throwing = id => { window.__arrivals.n++; window.__arrivals.what.push('dice:' + id); t(id); };
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => { if (n.classList && n.classList.contains('card')) {
    window.__arrivals.n++; window.__arrivals.what.push('card:' + n.textContent.trim().slice(0, 60)); } })))
    .observe(document.getElementById('cards') || document.body, { childList: true }); }"""


def rolls_open(page: Page) -> None:
    if page.evaluate("document.body.classList.contains('rolls-closed')"):
        page.locator(".rs-edge").click(timeout=5000)


def heal_apply(t: Table, seat: str = "player2") -> None:
    """Healing applied from Table rolls (Brett's test, Nov 16): Levi rolls Cure Wounds and Cathartic's player applies
    it. It reaches Cathartic's real sheet; the other seats saw the roll arrive once and throw no dice again when it's
    applied; and the Hit Points beside Cathartic's name in the DM's Apply to… follow the sheet."""
    sheet = t.sheet("player2")
    cath = t.battle("player2")
    levi = t.battle("player4")
    dm = t.page("dm", f"{BETA}/campaign")
    connects(t, cath)
    start, down = hp(cath), record(sheet)["removedHitPoints"]
    change_hp(cath, 0, 3)
    t.expect("Cathartic is hurt by 3", lambda: hp(cath) == start - 3, 10)
    t.expect("D&D Beyond confirms the hurt", lambda: settled(cath), SLOW)
    hurt = start - 3
    for p in (cath, dm):
        rolls_open(p)
        p.evaluate(WATCH_ARRIVALS)
    levi_id = int(re.search(r"/characters/(\d+)", levi.url).group(1))
    make = """async ([id, label]) => { const r = await fetch('/rolls', { method: 'POST', headers: { 'X-Requested-With': 'fetch' },
        body: new URLSearchParams({ character: id, kind: 'heal', label, dmg: '2d8+3', to: 'table' }) });
        const j = await r.json(); if (!j.roll) throw new Error('roll refused: ' + (j.error || r.status)); return j.roll.id; }"""
    other = levi.evaluate(make, [levi_id, "Healing Word"])  # (still waiting after the first is applied: its list shows Cathartic's Hit Points)
    rid = levi.evaluate(make, [levi_id, "Cure Wounds"])
    t.expect("the other seats see the roll arrive", lambda: cath.evaluate("window.__arrivals.n") > 0 and dm.evaluate("window.__arrivals.n") > 0, 20)
    for p in (cath, dm):
        p.evaluate(WATCH_ARRIVALS)  # (counting again from here)
    cath_id = re.search(r"/characters/(\d+)", cath.url).group(1)
    item = cath.locator(f'#roll-log .roll-item[data-id="{rid}"]')
    button = item.locator(f'[data-modal-url*="/characters/{cath_id}/hp?roll={rid}"]').first
    t.expect("Apply to Cathartic is on the roll", lambda: button.count() > 0, 20)
    fold = item.locator("details.roll-apply-to > summary")  # (a seat that plays several characters picks from Apply to…'s list)
    if fold.count() and not button.is_visible():
        fold.first.click(timeout=5000)
    button.click(timeout=8000)
    cath.wait_for_timeout(800)
    cath.locator('.peek.open .hp-form button[type="submit"]:not([disabled])').first.click(timeout=10000)
    t.expect("Cathartic is healed", lambda: hp(cath) > hurt, 15)
    t.expect("D&D Beyond confirms the healing", lambda: settled(cath), SLOW)
    healed = hp(cath)
    t.expect("the real sheet shows it", lambda: on_sheet_hp(sheet, healed, down + (start - healed)), SLOW)
    cath.wait_for_timeout(4000)
    seen = {name: p.evaluate("window.__arrivals.what") for name, p in (("Cathartic's page", cath), ("the DM's", dm))}
    print("  arrived after applying:", seen, flush=True)
    rerolled = [w for ws in seen.values() for w in ws if w in (f"dice:{rid}", f"dice:{other}") or "Cure Wounds" in w]
    t.expect("no seat threw the heal's dice again when it was applied", lambda: not rerolled, 2)
    pill = f'[data-hp-of="{cath_id}"]'
    beside = f'#roll-log .roll-item[data-id="{other}"] {pill}'
    t.expect("the DM's Hit Points beside Cathartic (on the other roll) follow the sheet",
             lambda: dm.evaluate(f"(document.querySelector('{beside}') || {{dataset: {{}}}}).dataset.hp || ''").startswith(f"{healed}/"), 20)
    if healed != start:  # (tidy: back to where it started)
        cath.keyboard.press("Escape")
        change_hp(cath, 1 if healed < start else 0, abs(start - healed))
        t.expect("Cathartic is back where it started", lambda: hp(cath) == start, 15)
        t.expect("D&D Beyond confirms it", lambda: settled(cath), SLOW)


def condition(t: Table, seat: str = "player2", name: str = "Poisoned") -> None:
    """A condition started in askdnd lands on the real sheet; ended in askdnd, it leaves it. On a miss it prints what the
    sheet's page sent to D&D Beyond meanwhile, askdnd's own writes among them (issue 366, Dec 17: an End never sent; the
    first such run showed only askdnd's own write, so no save of the sheet's own caused it)."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    sent: list[str] = []
    if hasattr(sheet, "on"):  # (the sheet's own page; through the DM it's the DM's page standing in, `Remote`)
        sheet.on("request", lambda r: sent.append(f"{time.strftime('%H:%M:%S', time.gmtime())} {r.method} {r.url.split('?')[0][-70:]}")
                 if r.method != "GET" and "character-service" in r.url else None)
    misses = len([x for x in t.results if x[0] is False])
    pill = f'details.cond-pill:not(.cond-add):has-text("{name}")'
    page.locator("details.cond-add").wait_for(timeout=10000)  # (the condition row is drawn: its pills with it)
    if page.locator(pill).count():  # (left over from a first try that missed: ended in askdnd too, not only on the sheet; Nov 23)
        page.locator(f"{pill} > summary").first.click(timeout=5000)
        page.locator(f'{pill} button:has-text("End")').first.click(timeout=5000)
        t.expect("a condition left over is ended first", lambda: page.locator(pill).count() == 0, 15)
    page.locator("details.cond-add > summary").click(timeout=5000)
    page.locator(f'.ls-chip:has-text("{name}")').first.click(timeout=5000)
    t.expect("the condition shows on Battle", lambda: page.locator(f'.cond-pill:has-text("{name}")').count() > 0, 8)
    t.expect("it reaches the real sheet", lambda: on_sheet_condition(sheet, name), SLOW)
    page.wait_for_timeout(1500)
    if page.locator("details.cond-add[open]").count():  # (its picker never in the way: closed as a person would)
        page.keyboard.press("Escape")
    page.locator(f"{pill} > summary").first.click(timeout=5000)
    page.locator(f'{pill} button:has-text("End")').first.click(timeout=5000)
    ended = time.time()
    gone = t.expect("it ends on Battle", lambda: page.locator(pill).count() == 0, 15)
    left = t.expect("it leaves the real sheet", lambda: not on_sheet_condition(sheet, name), SLOW)
    watch_condition(t, page, sheet, pill, name, ended, gone and left)
    if len([x for x in t.results if x[0] is False]) > misses:
        what = ("; ".join(sent[-12:]) or "nothing but reads") if hasattr(sheet, "on") else "not watched (through the DM)"
        print(f"  the sheet's page sent (askdnd's own writes too): {what} (End at {time.strftime('%H:%M:%S', time.gmtime(ended))} UTC)", flush=True)


WATCH = 45  # (seconds the condition is watched after End: Dec 15, issue 366)


def watch_condition(t: Table, page: Page, sheet, pill: str, name: str, ended: float, settled: bool) -> None:
    """After End, Battle and the real sheet read every 2 seconds, each change printed with its UTC time and seconds
    since End, so a miss can be laid beside askdnd's Sync page (Dec 15, issue 366: on 4 of 5 missed nights the pill
    stayed on Battle after End, while six runs by hand and D&D Beyond itself, 3 of 3, ended it within a second; the
    guess, a read from D&D Beyond landing after End and putting it back, needs the moment it happens). A condition that
    went from both and comes back is its own miss; one that never went is already a miss, and gets its timeline and,
    still on Battle at the end, a reload: whether askdnd itself still has it or only the page."""
    last, back, read, start = None, False, False, time.time()  # (45 seconds from now: the sheet's wait may have used them)
    while time.time() - start < WATCH:
        try:
            battle = page.locator(pill).count() > 0
        except Exception as e:
            battle = f"Battle not read ({type(e).__name__})"
        try:  # (read apart: a sheet that can't be read never hides what Battle shows)
            on_sheet = on_sheet_condition(sheet, name)
            read = True
        except Exception as e:
            on_sheet = f"the sheet not read ({type(e).__name__})"
        now = (battle, on_sheet)
        if now != last:
            seen = "; ".join(x if isinstance(x, str) else (("Battle shows it", "the sheet has it")[i] if x else ("Battle doesn't", "the sheet doesn't")[i])
                             for i, x in enumerate(now))
            print(f"  watch {time.strftime('%H:%M:%S', time.gmtime())} UTC, {time.time() - ended:.0f}s after End: {seen}", flush=True)
            back = back or (settled and any(x is True for x in now))
            last = now
        page.wait_for_timeout(2000)
    if settled and not read:
        print("  the sheet couldn't be read during the watch: judged by Battle alone", flush=True)
    if settled:
        t.note(not back, f"it stays ended for {WATCH} seconds")
        print("PASS" if not back else "FAIL", f"it stays ended for {WATCH} seconds", flush=True)
    else:
        try:  # (only a look: a page too slow to reload is said, never a second miss)
            if page.locator(pill).count():
                page.reload()
                page.locator("details.cond-add").wait_for(timeout=10000)
                print(f"  after a reload, Battle {'still shows it' if page.locator(pill).count() else 'no longer shows it'}", flush=True)
        except Exception as e:
            print(f"  the reload to look again didn't finish ({type(e).__name__})", flush=True)


# D&D Beyond's record read as its own sheet reads it (and the extension: ddb-page.js `character`): signed in with a
# token, custom items included. Nov 2: a read with the browser's cookies alone lagged a change by a minute or more
# (three misses in round 3, each confirmed by askdnd's own read within seconds), so it's never used.
READ = """async url => {
  const t = await fetch('https://auth-service.dndbeyond.com/v1/cobalt-token', {method: 'POST', credentials: 'include'}).then(r => r.json());
  return fetch(url, {headers: {Authorization: 'Bearer ' + t.token, Accept: 'application/json'}, cache: 'no-store'}).then(r => r.json());
}"""


def record(sheet: Page) -> dict:
    """The sheet as D&D Beyond itself keeps it, so a run never relies on a label on either page."""
    cid = sheet.url.split("/characters/")[1].split("/")[0].split("?")[0]
    return record_of(sheet, cid)


def changes(before, after, path: str = "") -> list[tuple[str, object, object]]:
    """Every value that differs between two records, leaving out what D&D Beyond works out or stamps by itself (and the
    lists of what a choice could be, which change when D&D Beyond adds content: Nov 4, a feat's spell list; what's
    chosen is still compared). A creature is compared by what it is: one let go of and learned again (a Wild Shape form,
    Nov 15) comes back as a new row, its id D&D Beyond's own."""
    if path == ".creatures" and isinstance(before, list) and isinstance(after, list):
        before, after = ([{k: v for k, v in x.items() if k != "id"} if isinstance(x, dict) else x for x in xs] for xs in (before, after))
    if isinstance(before, dict) and isinstance(after, dict):
        return [c for k in sorted(set(before) | set(after))
                if k not in ("dateModified", "providedFrom", "readonlyUrl", "definition", "choiceDefinitions", "optionIds")
                for c in changes(before.get(k), after.get(k), f"{path}.{k}")]
    if isinstance(before, list) and isinstance(after, list) and before and after and all(isinstance(x, dict) for x in before + after):
        # (D&D Beyond's lists come in any order, ids not always unique. Entries are paired by what they are, so one that
        # appears or goes is its own change, `{+}` or `{-}`, and a change inside another entry is still seen)
        order = lambda x: (str(x.get("id")), json.dumps(x, sort_keys=True, default=str))
        groups: dict = {}
        for side, items in ((0, before), (1, after)):
            for x in sorted(items, key=order):
                groups.setdefault(_entry(x), ([], []))[side].append(x)
        found = []
        for key, (was, now) in sorted(groups.items(), key=lambda g: str(g[0])):
            found += [c for i, (a, b) in enumerate(zip(was, now)) for c in changes(a, b, f"{path}[{key[2] or key[0]}#{i}]" if len(before) != len(after) else f"{path}[{i}]")]
            found += [(f"{path}{{-}}", x, None) for x in was[len(now):]] + [(f"{path}{{+}}", None, x) for x in now[len(was):]]
        if len(before) == len(after) and not any(p.endswith(("{-}", "{+}")) for p, _, _ in found):
            # (the same entries: compared in order, as always, so paths stay the familiar [i])
            return [c for i, (a, b) in enumerate(zip(sorted(before, key=order), sorted(after, key=order))) for c in changes(a, b, f"{path}[{i}]")]
        return found
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [c for i, (a, b) in enumerate(zip(before, after)) for c in changes(a, b, f"{path}[{i}]")]
    return [] if before == after else [(path, before, after)]


def _entry(x: dict) -> tuple:
    """What a list entry is, for pairing: its id, and for a granted spell or action where it comes from."""
    d = x.get("definition") if isinstance(x.get("definition"), dict) else {}
    return (x.get("id"), d.get("id"), d.get("name"), x.get("componentId"), x.get("componentTypeId"))


def _rebuilt(path: str) -> bool:
    """D&D Beyond's own rebuilding, not a change anyone made (Nov 10: after any save, its record lists granted spells and
    actions with more or fewer duplicate copies, Find Steed four times or two, and its lookup of choices' names gains or
    loses entries; the sheet itself shows the same spells either way, and the two copies it serves for a while
    disagree). A granted entry appearing or going under spells or actions, or a choice name looked up."""
    return bool(re.match(r"\.(spells|actions)\.\w+\{[+-]\}$", path)) or path.startswith(".choices.definitionKeyNameMap.")


def steady(diff: list) -> list:
    """What a run changed: `diff` without D&D Beyond's own rebuilding (`_rebuilt`)."""
    return [c for c in diff if not _rebuilt(c[0])]


def show(diff: list) -> str:
    return "; ".join(f"{path} {str(a)[:60]} to {str(b)[:60]}" for path, a, b in diff[:8]) + (f" and {len(diff) - 8} more" if len(diff) > 8 else "") or "nothing"


def go(page: Page, opener) -> None:
    """Opens a live state window and waits for its main button."""
    opener.click(timeout=8000)
    page.wait_for_selector("[data-use-go]", timeout=8000)


def changed(t: Table, sheet: Page, before: dict, what: str, seconds: float = SLOW) -> list:
    """Waits for D&D Beyond's own record to differ from `before` (by more than its own rebuilding: `steady`)."""
    t.expect(what, lambda: bool(steady(changes(before, record(sheet)))), seconds)
    diff = steady(changes(before, record(sheet)))
    print("  D&D Beyond:", show(diff), flush=True)
    return diff


def undone(t: Table, sheet: Page, before: dict, what: str, seconds: float = SLOW) -> None:
    """Waits for D&D Beyond's own record to be `before` again, its own rebuilding aside (`steady`)."""
    t.back(what, lambda: not steady(changes(before, record(sheet))), seconds)


def undo(page: Page) -> bool:
    """The corner card's Undo, if its card is still up: a card with a button stays 20 seconds (app.js), and D&D Beyond
    can take longer than that to show the change. False when it's gone, and the run puts the change back another way."""
    button = page.locator('#cards button:has-text("Undo")')
    try:  # (counted while the card was up, it can go before the press lands: riders, Nov 9 to 12)
        if button.count():
            button.last.click(timeout=3000)
            return True
    except Exception:
        pass
    print("  (Undo's card had gone: put back another way)", flush=True)
    return False


BACK = '[data-use-go][data-to="back"]'  # (a count's Give one back: app/templates/_count_window.html)


def offered(t: Table, page: Page, opener, button: str, what: str, seconds: float = 30) -> bool:
    """A window (a count's, or Heroic Inspiration's) opened, and opened again, until it offers `button` pressable, as a
    person would look again; it's left open. The window says what askdnd holds as it opens, and askdnd can take a few
    seconds more than D&D Beyond to have a change (issue 163, Dec 8: opened at once, a count's window still said none
    spent with Give one back greyed, and the run waited 30 seconds on that button and stopped, most nights since Nov 2;
    Heroic Inspiration's offered the change just made, so the change back never happened). A miss says what askdnd's
    window said. Two misses in a row stop the run (`Stop`): askdnd isn't answering, and the rest of it would only wait."""
    target = page.locator(f"{button}:visible")
    start = time.time()
    while True:  # (on the clock: one look can take seconds, so not `expect`'s count of tries)
        t.in_time()
        try:
            page.keyboard.press("Escape")  # (a window left open: this one opens afresh)
            go(page, opener())
            if target.count() > 0 and target.first.is_enabled():
                took = time.time() - start
                t.note(True, what, took)
                print("PASS", what, f"(slow: {took:.0f} seconds)" if took > 10 else "", flush=True)
                t.offer_misses = 0
                return True
        except Exception:
            pass
        if time.time() - start >= seconds:
            break
        page.wait_for_timeout(1000)
    t.note(False, what, time.time() - start)
    print("FAIL", what, flush=True)
    try:
        print("   askdnd's window said:", page.locator(".roll-win .use-cost").first.inner_text(timeout=2000), flush=True)
    except Exception:
        pass
    page.keyboard.press("Escape")
    t.offer_misses += 1
    if t.offer_misses >= 2:
        raise Stop("two windows in a row didn't offer it")
    return False


def undo_or_tidy(t: Table, page: Page, sheet, before: dict, what: str, seat: str, ddb: int | None = None) -> None:
    """The corner card's Undo, then D&D Beyond back as before; with the card gone (it stays 20 seconds, and D&D Beyond
    can take longer to show the change), the sheet is put right on D&D Beyond itself (`tidy`), as `undo` promises: the
    run's own leftover never becomes a later run's miss (Dec 8: riders' Focus Point, left spent on No Name (twin) when
    its card had gone, made no-name-twin-every miss "put back" on 20 nights)."""
    if undo(page):
        undone(t, sheet, before, what)
    else:
        tidy(t, seat, ddb)


def spell_window(page: Page) -> None:
    """The Spell Book, then the cast window of the first spell with a slot to spend (a cantrip with Concentration has none)."""
    page.locator(".spellbook-btn").first.click(timeout=8000)
    page.wait_for_selector('.sb-actions button[data-use-url*="/cast?"]', timeout=8000)
    rows = page.locator('.sb-actions button[data-use-url*="/cast?"]')
    for i in range(rows.count()):
        go(page, rows.nth(i))
        if page.locator('select[name="way"] option').count():
            return
        page.locator(".rp-x").first.click()


def cast(t: Table, seat: str = "player3") -> None:
    """Cast spends a real slot, shown on D&D Beyond; Undo gives it back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    spell_window(page)
    print("  spell:", page.locator(".rw-title").first.inner_text(), page.locator('select[name="way"] option').all_inner_texts(), flush=True)
    level = page.locator('select[name="way"] option:checked').first.get_attribute("data-level") or "1"
    page.locator("[data-use-go]").first.click()
    changed(t, sheet, before, "the slot is spent on D&D Beyond")
    if not undo(page):
        page.goto(page.url, wait_until="domcontentloaded")  # (Battle afresh: the Spell Book closed)
        if offered(t, page, lambda: page.locator(f'[data-use-url$="/count?field=slot:{level}"]:visible').first, BACK, "askdnd's window offers the slot back"):
            page.locator(f"{BACK}:visible").first.click(timeout=8000)
    undone(t, sheet, before, "Undo gives the slot back on D&D Beyond")


def aid(t: Table, seat: str = "player3") -> None:
    """Aid (Roadmap item 19, extension 0.14.0; Vi's seat): cast on Vi alone, the sheet's Hit Point Max Modifier goes up 5
    on D&D Beyond and Battle's tile says +5 Aid; End Aid in the Hit Points panel takes exactly 5 off again; then the slot
    is given back and the sheet is as it was."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    start, me = record(sheet), cid_of(page)
    bonus = lambda d: d.get("bonusHitPoints") or 0
    if page.locator("[data-aid-on]:visible").count():  # (an earlier try left it: ended first, so this one isn't stopped; issue 355)
        page.locator("[data-aid-on]:visible").first.click(timeout=8000)
        page.locator("[data-gift-end]:visible").first.click(timeout=8000)
        # (askdnd's label goes at once, D&D Beyond's own +5 a moment later: that's what the run starts from)
        t.expect("an Aid left by an earlier try is ended", lambda: bonus(record(sheet)) == bonus(start) - 5, SLOW)
        page.goto(page.url, wait_until="domcontentloaded")
        start = record(sheet)
        if seat in t.found and bonus(t.found[seat]) == bonus(start) + 5:  # (ended is as it should be: not a change to put back)
            t.found[seat]["bonusHitPoints"] = start.get("bonusHitPoints")
    page.locator(".spellbook-btn").first.click(timeout=8000)
    go(page, page.locator('.sb-actions button[data-use-url*="/cast?key=spell%3AAid"]').first)
    win = page.locator(".roll-win").first
    t.expect("Aid's window lists the party", lambda: win.locator("[data-aid] input[name=aid]:enabled").count() > 0, 10)
    for box in win.locator("[data-aid] input[name=aid]").all():  # (Vi alone: no other seat's sheet is changed)
        if box.is_checked() != (box.get_attribute("value") == me):
            box.click(timeout=3000)
    level = win.locator('select[name="way"] option:checked').first.get_attribute("data-level") or "2"
    win.locator("[data-use-go]").first.click()
    t.expect("the Max Modifier goes up 5 on D&D Beyond", lambda: bonus(record(sheet)) == bonus(start) + 5, SLOW)
    t.expect("Battle's tile says +5 Aid", lambda: page.locator("[data-aid-on]:visible").count() > 0, 20)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")  # (the Spell Book stays open after a cast, over the tile)
    page.locator("[data-aid-on]:visible").first.click(timeout=8000)  # (the Hit Points panel)
    page.locator("[data-gift-end]:visible").first.click(timeout=8000)
    t.back("End Aid takes the 5 off again", lambda: bonus(record(sheet)) == bonus(start), SLOW)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")
    if offered(t, page, lambda: page.locator(f'[data-use-url$="/count?field=slot:{level}"]:visible').first, BACK, "askdnd's window offers the slot back"):
        page.locator(f"{BACK}:visible").first.click(timeout=8000)
    undone(t, sheet, start, "the sheet is as it was")


def mastery(t: Table, seat: str = "player4") -> None:
    """Change a mastery (Roadmap item 19, extension 0.14.0, no gate since Dec 8; Big C (twin), player4's, whose
    masteries are the Weapon Mastery feat's choices: docs/plans/2026-11-30-bridge-update-recorded.md; Test Fighter's are
    kept another way, and askdnd says to change them on D&D Beyond): the Sheet's Change a mastery puts another weapon in
    the first mastery on D&D Beyond, and the corner card's Undo puts back the one it replaced."""
    _, ddb, name, _ = TWINS["big-c-twin"]
    sheet = t.sheet(seat, ddb=ddb)
    page = t.battle_of(seat, name)
    connects(t, page)
    start = record(sheet)
    page.goto(page.url.split("/battle")[0], wait_until="domcontentloaded")  # (the Sheet)
    weapons = page.locator("[data-mastery-weapon]:visible option:not([disabled])")

    def change(to: str = "", instead_of: str = "") -> str:
        """The mastery of `instead_of` (else the first) changed to the weapon `to` (else the first offered): its name."""
        go(page, page.locator("[data-change-mastery]:visible").first)
        t.expect("the window offers a weapon", lambda: weapons.count() > 0, 10)
        if instead_of:
            page.locator("[data-mastery-slots]:visible label", has_text=instead_of).first.click(timeout=3000)
        to = to or weapons.first.get_attribute("value")
        name = page.locator(f'[data-mastery-weapon]:visible option[value="{to}"]').first.inner_text().split(" · ")[0].strip()
        page.locator("[data-mastery-weapon]:visible").first.select_option(to)
        t.left.setdefault(ddb, (own, name))  # (before the press: a change D&D Beyond shows late is put back too; issue 484)
        page.locator('[data-use-go][data-to="change"]:visible').first.click(timeout=8000)
        return name

    # (each mastery by its weapon: D&D Beyond gives a choice a new id, and its modifiers new ids, each time it's set)
    held = lambda d: sorted(c.get("optionValue") or 0 for c in (d.get("choices") or {}).get("feat") or [] if c.get("componentId") == WEAPON_MASTERY_FEAT)

    as_it_was = lambda: held(record(sheet)) == t.left[ddb][0]

    def put_back() -> None:
        """The twin's own masteries back, whatever is there now: nothing to do when they are, and only waited for when
        askdnd has them back already (Undo made, D&D Beyond late to show it)."""
        if not all(as_it_was() for _ in range(STEADY)):
            page.goto(page.url, wait_until="domcontentloaded")
            mine, instead_of = t.left[ddb]
            gone = [w for w in mine if w not in held(record(sheet))]
            go(page, page.locator("[data-change-mastery]:visible").first)
            there = page.locator("[data-mastery-slots]:visible label", has_text=instead_of).count()
            page.keyboard.press("Escape")
            if gone and there:
                page.goto(page.url, wait_until="domcontentloaded")
                change(str(gone[0]), instead_of=instead_of)
            if not t.back("the twin has its own mastery back", as_it_was, SLOW):
                return
        del t.left[ddb]
    own = held(start)
    if ddb in t.left:  # (the try before this one couldn't: this one starts from the twin as it was)
        put_back()
        if ddb in t.left:
            return
        page.goto(page.url, wait_until="domcontentloaded")
        own = held(record(sheet))
    change()
    if not t.expect("the mastery changes on D&D Beyond", lambda: held(record(sheet)) != own, SLOW):
        return  # (still to put back: the next try starts with it)
    pressed = undo(page)
    if not pressed:  # (a miss: the card's Undo is what this run is for; the twin still gets its mastery back below)
        t.expect("the corner card offers Undo", lambda: False, 0)
    if pressed and t.back("Undo puts the weapon back on D&D Beyond", as_it_was, SLOW):
        del t.left[ddb]
    else:
        put_back()  # (the twin keeps its own mastery whatever happened: issue 355)


def give_homebrew(t: Table, seat: str = "player3") -> None:
    """A homebrew item given from DM Tools (Roadmap item 19, extension 0.14.0; the DM's seat and Vi's): it waits for
    Vi's player as a card; Take it puts it on her D&D Beyond sheet as a custom item; the DM's Take back takes it off."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    start, me = record(sheet), cid_of(page)
    named = lambda d: [c for c in d.get("customItems") or [] if c.get("name") == GIVEN]
    if named(start):
        raise AssertionError(f"Vi already carries a custom {GIVEN}: an earlier run left it")
    dm = t.page("dm", f"{SITE}/c/vtt-test/dm")
    dm.locator(f'[data-modal-url*="/dm/items/{GIVEN_KEY}?"]').first.click(timeout=8000)
    dm.locator('[data-do="hb-give-open"]').first.click(timeout=8000)
    dm.locator(f'[data-give-to="{me}"] input[name=character]').check(timeout=8000)  # (the window's data-dm-give is on its head)
    dm.locator('[data-do="hb-give"]').click(timeout=8000)
    take = page.locator("#cards [data-gift] button:has-text('Take it')")
    t.expect("Vi's page gets the Take it card", lambda: take.count() > 0, 30)
    take.first.click(timeout=8000)
    t.expect("the item is on D&D Beyond as a custom item", lambda: len(named(record(sheet))) == 1, SLOW)
    page.wait_for_timeout(1500)
    dm.goto(f"{SITE}/c/vtt-test/dm", wait_until="domcontentloaded")
    dm.locator(f'[data-modal-url*="/dm/items/{GIVEN_KEY}?"]').first.click(timeout=8000)
    dm.locator('[data-do="hb-give-open"]').first.click(timeout=8000)
    dm.locator('[data-do="hb-take-back"]').first.click(timeout=8000)
    undone(t, sheet, start, "Take back takes it off the sheet")


WEAPON_MASTERY_FEAT = 1789212  # (D&D Beyond's Weapon Mastery feat: docs/plans/2026-11-30-bridge-update-recorded.md)
GIVEN, GIVEN_KEY = "Card test item", "card-test-item"  # (a homebrew item in VTT test's DM Tools; never on a sheet between runs)


def resource(t: Table, seat: str = "player3") -> None:
    """A resource counted down in askdnd counts down on D&D Beyond, and comes back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    count = page.locator('.res-go[data-use-url*="/count"]').count()
    print("  resources:", count, flush=True)
    go(page, page.locator('.res-go[data-use-url*="/count"]').first)
    page.locator('[data-use-go][data-to="use"]').first.click()
    changed(t, sheet, before, "the use is spent on D&D Beyond")
    if offered(t, page, lambda: page.locator('.res-go[data-use-url*="/count"]').first, BACK, "askdnd's window offers it back"):
        page.locator(f"{BACK}:visible").first.click(timeout=8000)
        undone(t, sheet, before, "giving it back restores D&D Beyond")


def coins_window(page: Page, do: str, amount: int = 1, **picks: str) -> None:
    """The Coins window on Sheet › Items (app/coins.py): its tab (Spend, Gain, Move), how many gold, the places, its button."""
    tab = page.locator('[data-tab="t-items"]:visible').first
    if tab.get_attribute("aria-selected") != "true":
        tab.click(timeout=8000)
    for tries in (1, 2):  # (Nov 4: the window opened and was gone before its button, with the page drawn again around it)
        go(page, page.locator('[data-use-url$="/coins"]:visible').first)
        try:
            win = page.locator(".roll-win").first
            if do != "spend":
                win.locator(f'.coins-do [data-use-url$="do={do}"]').click(timeout=5000)
                win.locator(f'[data-coins-go][data-to="{do}"]').wait_for(timeout=5000)
            win.locator('input[name="amount"]').fill(str(amount), timeout=5000)
            for name, value in picks.items():
                win.locator(f'select[name="{name}"]').select_option(value, timeout=5000)
            win.locator("[data-coins-go]").click(timeout=5000)
            break
        except PlaywrightTimeout:
            if tries == 2:
                raise
            print("  the coins window closed before its button: opened again", flush=True)
            page.wait_for_timeout(2000)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    page.wait_for_selector(".roll-win", state="detached", timeout=8000)  # (Nov 4: the next window opened while this
    page.wait_for_timeout(1000)                                         # one closed, and the page swapped under it)


def coins(t: Table, seat: str = "player3") -> None:
    """Coins gained in askdnd land on D&D Beyond; spending them takes them off; moving one into a bag puts it there (its
    Backpack, kept on the sheet for this, Nov 7) and moving it back takes it out."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    page.goto(page.url.replace("/battle", ""), wait_until="domcontentloaded")
    coins_window(page, "gain")
    changed(t, sheet, before, "the coin is on D&D Beyond")
    coins_window(page, "spend")
    undone(t, sheet, before, "spending it takes it off")
    bag = next((i for i in before["inventory"] if (i.get("definition") or {}).get("isContainer")), None)
    if bag is None:
        t.note(False, f"{seat}'s sheet has a bag to move coins into (docs/testing-setup.md)")
        return
    coins_window(page, "move", **{"from": "me", "into": str(bag["id"])})
    t.expect("a gold moved into the bag is in it on D&D Beyond",
             lambda: ((item(record(sheet), bag["id"]).get("currency") or {}).get("gp") or 0) == ((bag.get("currency") or {}).get("gp") or 0) + 1, SLOW)
    coins_window(page, "move", **{"from": str(bag["id"]), "into": "me"})
    undone(t, sheet, before, "moving it back puts it back")


def spent(data: dict) -> int:
    return sum((x.get("limitedUse") or {}).get("numberUsed") or 0 for group in data["actions"].values() for x in group or [])


def rest_window(page: Page, kind: str) -> None:
    page.locator('[data-panel-url$="/vital/hp"]').first.click()
    go(page, page.locator(f'[data-use-url$="/rest?kind={kind}"]').first)
    print(f"  {kind} rest lists:", page.locator(".rest-list li").all_inner_texts(), flush=True)


def rests(t: Table, seat: str = "player3") -> None:
    """A Short Rest spends a real Hit Point Die and heals; a Long Rest brings the die and the Hit Points back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    change_hp(page, 0, 3)
    t.expect("D&D Beyond confirms the damage", lambda: settled(page), SLOW)
    page.wait_for_timeout(1500)
    start = record(sheet)
    print("  before the rest:", start["removedHitPoints"], "down,", [c.get("hitDiceUsed") for c in start["classes"]], "Hit Point Dice used", flush=True)
    rest_window(page, "short")
    page.locator('select[name^="dice_"]').first.select_option("1")
    page.locator("[data-use-go]").first.click()
    t.expect("a Hit Point Die is spent on D&D Beyond", lambda: sum(c.get("hitDiceUsed") or 0 for c in record(sheet)["classes"]) > sum(c.get("hitDiceUsed") or 0 for c in start["classes"]), SLOW)
    print("  after the Short Rest:", show(changes(start, record(sheet))), flush=True)
    page.wait_for_timeout(2500)
    page.keyboard.press("Escape")
    page.goto(page.url, wait_until="domcontentloaded")
    name = next(x["name"] for group in start["actions"].values() for x in group or []
                if (x.get("limitedUse") or {}).get("resetType") == 2 and x["limitedUse"].get("maxUses"))  # (back on a Long Rest)
    go(page, page.locator(f'.res-go[data-use-url*="/count"]:has-text("{name}")').first)
    page.locator('[data-use-go][data-to="use"]').first.click()
    t.expect("a use is spent before the Long Rest", lambda: spent(record(sheet)) > spent(start), SLOW)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    spell_window(page)
    page.locator("[data-use-go]").first.click()
    t.expect("a slot is spent before the Long Rest", lambda: any(x["used"] for x in record(sheet)["spellSlots"]), SLOW)
    page.wait_for_timeout(2500)
    page.goto(page.url, wait_until="domcontentloaded")
    middle = record(sheet)
    print("  before the Long Rest:", middle["removedHitPoints"], "down,", spent(middle), "uses spent,", [x["used"] for x in middle["spellSlots"]], "slots used", flush=True)
    rest_window(page, "long")
    page.locator("[data-use-go]").first.click()
    t.expect("the Long Rest gives Hit Point Dice back on D&D Beyond", lambda: not any(c.get("hitDiceUsed") for c in record(sheet)["classes"]), SLOW)
    t.expect("the Long Rest gives Hit Points back on D&D Beyond", lambda: record(sheet)["removedHitPoints"] == 0, 15)
    t.expect("the Long Rest gives slots back on D&D Beyond", lambda: not any(x["used"] for x in record(sheet)["spellSlots"]), SLOW)
    t.expect("the Long Rest gives the use back on D&D Beyond", lambda: spent(record(sheet)) <= spent(start), 70)
    print("  after the Long Rest:", show(changes(middle, record(sheet))), flush=True)


def mode(page: Page, which: str) -> None:
    """Hit points' panel, then one of its windows: Damage, Heal or Temporary HP."""
    page.locator('[data-panel-url$="/vital/hp"]').first.click()
    page.locator(f'.hp-open [data-modal-url$="mode={which}"]').first.click(timeout=8000)


def hp_window(page: Page, which: str, amount: int) -> None:
    mode(page, which)
    page.locator('.peek.open .hp-form input[name="amount"]').first.fill(str(amount), timeout=8000)
    page.locator('.peek.open .hp-form input[name="amount"]').first.press("Tab")
    page.wait_for_timeout(800)
    # Temporary HP: the player's choice is to take the new ones, pressed until the window says so (before PR 148, a late
    # redraw from typing the amount could put it back on Keep)
    for _ in range(8 if which == "temp" else 0):
        if f"Set {amount} temp" in page.locator(".peek.open .hp-form button[type=submit]").first.inner_text():
            break
        page.locator('.peek.open .hp-take label:has(input[value="1"])').first.click(timeout=5000)
        page.wait_for_timeout(1000)
    page.locator('.peek.open .hp-form button[type="submit"]:not([disabled])').first.click(timeout=10000)  # (once its working has caught up)
    page.wait_for_timeout(800)
    page.keyboard.press("Escape")


def temp_hp(t: Table, seat: str = "player2") -> None:
    """Temporary Hit Points given in askdnd land on the real sheet; damage takes them first and leaves Hit Points be."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    start = record(sheet)
    hp_window(page, "temp", 5)
    t.expect("D&D Beyond has 5 Temporary Hit Points", lambda: record(sheet)["temporaryHitPoints"] == 5, SLOW)
    page.wait_for_timeout(1500)
    hp_window(page, "damage", 5)
    t.expect("damage takes the Temporary Hit Points first", lambda: record(sheet)["temporaryHitPoints"] == 0, SLOW)
    t.expect("and leaves Hit Points as they were", lambda: record(sheet)["removedHitPoints"] == start["removedHitPoints"], 5)


def unconscious(data: dict) -> bool:
    return any(c["id"] == 15 for c in data.get("conditions") or [])


def death_saves(t: Table, seat: str = "player2") -> None:
    """At 0 Hit Points: Unconscious and the marks start on the real sheet, a death save rolled in askdnd marks itself
    there, and healing clears the marks and ends Unconscious."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    start, now = record(sheet), hp(page)
    print("  hit points:", now, flush=True)
    hp_window(page, "damage", now)
    t.expect("D&D Beyond has 0 Hit Points and Unconscious", lambda: (lambda d: d["removedHitPoints"] >= start["removedHitPoints"] + now and unconscious(d))(record(sheet)), SLOW)
    t.expect("the Dying tile offers the death save", lambda: page.locator('[data-roll="death"]:visible').count() > 0, 15)
    page.wait_for_timeout(1500)
    page.locator('[data-roll="death"]:visible').first.click(modifiers=["Shift"])
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    marked = lambda d: (d["deathSaves"]["successCount"] or 0) + (d["deathSaves"]["failCount"] or 0) > 0 or d["removedHitPoints"] < start["removedHitPoints"] + now  # (a 20 is back with 1 Hit Point)
    t.expect("the death save marks the real sheet", lambda: marked(record(sheet)), SLOW)
    print("  death saves:", record(sheet)["deathSaves"], flush=True)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")
    back = record(sheet)["removedHitPoints"] - start["removedHitPoints"]
    hp_window(page, "heal", back)
    t.expect("healing clears the marks on D&D Beyond", lambda: not any((record(sheet)["deathSaves"][k] or 0) for k in ("successCount", "failCount")), SLOW)
    t.expect("and ends Unconscious", lambda: not unconscious(record(sheet)), 15)
    t.back("and Hit Points are back", lambda: record(sheet)["removedHitPoints"] == start["removedHitPoints"], 15)


def inspiration(t: Table, seat: str = "player2") -> None:
    """Heroic Inspiration given in askdnd lands on the real sheet; spending it takes it off."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    had = record(sheet)["inspiration"]
    try:
        for want in (not had, had):
            press = f'[data-use-go][data-to="{"gain" if want else "spend"}"]'  # (app/templates/_insp_window.html)
            if not offered(t, page, lambda: page.locator('[data-use-url$="/inspiration"]:visible').first, press,
                           f"askdnd's window offers to {'give' if want else 'spend'} it"):
                return
            page.locator(f"{press}:visible").first.click(timeout=8000)
            t.expect(f"D&D Beyond {'has' if want else 'no longer has'} it", lambda: record(sheet)["inspiration"] == want, SLOW)
        page.keyboard.press("Escape")
    finally:  # (a window that never offered the change back, or the run stopped: tidying doesn't know Heroic Inspiration)
        if record(sheet)["inspiration"] != had:
            print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [SHEETS[seat], [["PUT", "character/inspiration", {"inspiration": had}]]]), flush=True)


def exhaustion(t: Table, seat: str = "player2") -> None:
    """Exhaustion started in askdnd lands on the real sheet at its level; a new level follows, and ending it leaves."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    level = lambda: next((c.get("level") for c in record(sheet).get("conditions") or [] if c["id"] == 4), None)
    page.locator("details.cond-add > summary").click(timeout=5000)
    page.locator('.ls-chip:has-text("Exhaustion")').first.click(timeout=5000)
    t.expect("D&D Beyond has Exhaustion 1", lambda: level() == 1, 25)
    page.wait_for_timeout(1500)
    pill_ = 'details.cond-pill:not(.cond-add):has-text("Exhaustion")'
    page.locator(f"{pill_} > summary").first.click(timeout=5000)
    page.locator(f'{pill_} button[title="Exhaustion level 2"]').first.click(timeout=5000)
    t.expect("D&D Beyond has Exhaustion 2", lambda: level() == 2, 25)
    page.wait_for_timeout(1500)
    page.locator(f"{pill_} > summary").first.click(timeout=5000)
    page.locator(f'{pill_} button:has-text("End")').first.click(timeout=5000)
    t.expect("ending it takes it off D&D Beyond", lambda: level() is None, 25)


# What the inventory run needs on Cathartic's test sheet (D&D Beyond's 2024 items): added once, as its player would
STOCK = {"Potion of Healing": (8960641, 112130694, 3), "Staff of Healing": (9229097, 112130694, 1)}
STOCKING = """async ([id, want]) => {
  const t = await fetch('https://auth-service.dndbeyond.com/v1/cobalt-token', {method: 'POST', credentials: 'include'});
  const h = {'Content-Type': 'application/json', Authorization: 'Bearer ' + (await t.json()).token};
  const r = await fetch('https://character-service.dndbeyond.com/character/v5/inventory/item', {method: 'POST', headers: h,
    body: JSON.stringify({characterId: id, equipment: want.map(([e, type, n]) => ({entityId: e, entityTypeId: type, quantity: n,
      containerEntityId: id, containerEntityTypeId: 1581111423}))})});
  return r.status;
}"""


def stock(sheet: Page) -> dict:
    """The inventory rows the run uses, by name, adding any that are missing and topping up any run short first."""
    have = {i["definition"]["name"]: i for i in record(sheet)["inventory"]}
    missing = [list(v) for k, v in STOCK.items() if k not in have]
    short = [["PUT", "inventory/item/quantity", {"id": have[k]["id"], "quantity": n}] for k, (_, _, n) in STOCK.items() if k in have and have[k]["quantity"] < n]
    if missing:
        print("  adding to the test sheet:", [k for k in STOCK if k not in have], sheet.evaluate(STOCKING, [SHEETS["player2"], missing]), flush=True)
    if short:
        print("  topping up the test sheet:", sheet.evaluate(TIDYING, [SHEETS["player2"], short]), flush=True)
    if missing or short:
        have = {i["definition"]["name"]: i for i in record(sheet)["inventory"]}
    return have


def item(data: dict, iid: int) -> dict:
    return next(i for i in data["inventory"] if i["id"] == iid)


def item_panel(page: Page, cid: str, iid: int) -> None:
    """Sheet › Items, then the item's own panel."""
    page.goto(f"{SITE}/characters/{cid}", wait_until="domcontentloaded")
    tab = page.locator('[data-tab="t-items"]:visible').first
    tab.wait_for(timeout=15000)
    if tab.get_attribute("aria-selected") != "true":  # (the page may open on it: it remembers your last tab)
        tab.click(timeout=8000)
    page.locator(f'[data-panel-url*="ref=item%3A{iid}"]:visible').first.click(timeout=8000)
    page.wait_for_selector(".peek.open .peek-body", timeout=8000)


def press(page: Page, cid: str, iid: int, label: str) -> None:
    """The item's panel button with exactly this label, once askdnd's copy of the sheet has caught up to show it."""
    for _ in range(10):
        item_panel(page, cid, iid)
        button = page.locator(f'.peek.open button:text-is("{label}")')
        if button.count():
            button.first.click(timeout=8000)
            return
        page.wait_for_timeout(2000)
    raise TimeoutError(f"no {label} in the item's panel")


def bonus_use(page: Page, cid: str, iid: int):
    """Battle's Use for a potion: every potion is a Bonus Action, in its See all (issue 52), or pinned with nothing held
    back, its own row."""
    page.goto(f"{SITE}/characters/{cid}/battle", wait_until="domcontentloaded")
    see = page.locator('[data-econ-col="bonus"] .seeall [data-panel-url$="/all/bonus"]')
    page.locator('[data-econ-col="bonus"]').first.wait_for(timeout=8000)
    if see.count():
        see.first.click(timeout=8000)
    where = ".peek.open" if see.count() else '[data-econ-col="bonus"]'
    return page.locator(f'{where} [data-use-url$="/use/{iid}"]').first


def inventory(t: Table, seat: str = "player2") -> None:
    """Equip, attune, an item's count, its charges and a potion drunk through Use, each made in askdnd and confirmed on
    D&D Beyond's own record, then put back."""
    sheet = t.sheet(seat)
    have = stock(sheet)
    page = t.battle(seat)
    connects(t, page)
    cid = page.url.split("/characters/")[1].split("/")[0]
    staff, potion = have["Staff of Healing"]["id"], have["Potion of Healing"]["id"]
    start = record(sheet)
    for field, on, off in (("equipped", "Equip", "Unequip"), ("isAttuned", "Attune", "End attunement")):
        was = item(start, staff)[field]
        press(page, cid, staff, off if was else on)
        t.expect(f"{on}: D&D Beyond follows", lambda: item(record(sheet), staff)[field] != was, SLOW)
        press(page, cid, staff, on if was else off)
        t.back(f"{on}: and back", lambda: item(record(sheet), staff)[field] == was, SLOW)
    item_panel(page, cid, staff)
    used = lambda d: (item(d, staff).get("limitedUse") or {}).get("numberUsed") or 0
    go(page, page.locator('.peek.open [data-use-url*="field=charges"]').first)
    page.locator('[data-use-go][data-to="use"]').first.click()
    t.expect("a charge is spent on D&D Beyond", lambda: used(record(sheet)) == used(start) + 1, SLOW)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    def charges():  # (each look's Escape closes the item's panel too, where Charges is: opened again first; issue 335, Dec 9)
        item_panel(page, cid, staff)
        return page.locator('.peek.open [data-use-url*="field=charges"]').first

    if offered(t, page, charges, BACK, "askdnd's window offers the charge back"):
        page.locator(f"{BACK}:visible").first.click(timeout=8000)
    t.back("and given back", lambda: used(record(sheet)) == used(start), SLOW)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    bolts = have["Crossbow Bolts"]["id"]
    many = lambda d: item(d, bolts)["quantity"]
    for to, n, what in (("use", -1, "one is used on D&D Beyond"), ("back", 0, "and given back")):
        item_panel(page, cid, bolts)
        go(page, page.locator('.peek.open [data-use-url*="field=item"]').first)
        page.locator(f'[data-use-go][data-to="{to}"]').first.click()
        (t.expect if n else t.back)(f"Crossbow Bolts: {what}", lambda: many(record(sheet)) == many(start) + n, SLOW)
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")
    count = lambda d: item(d, potion)["quantity"]
    hp_window(page, "damage", 5)  # (so the potion's healing shows)
    hurt = start["removedHitPoints"] + 5
    t.expect("D&D Beyond has the damage", lambda: record(sheet)["removedHitPoints"] == hurt, SLOW)
    go(page, bonus_use(page, cid, potion))
    page.locator("[data-use-go]").first.click()
    t.expect("drinking a Potion of Healing takes one off D&D Beyond", lambda: count(record(sheet)) == count(start) - 1, SLOW)
    t.expect("and heals there", lambda: record(sheet)["removedHitPoints"] < hurt, SLOW)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")
    if undo(page):
        t.back("Undo puts the potion back on D&D Beyond", lambda: count(record(sheet)) == count(start), SLOW)
        t.back("and the healing", lambda: record(sheet)["removedHitPoints"] == hurt, SLOW)
    else:
        stock(sheet)
    page.wait_for_timeout(1500)
    healed = record(sheet)["removedHitPoints"] - start["removedHitPoints"]
    if healed > 0:
        hp_window(page, "heal", healed)
    t.back("and Hit Points are back", lambda: record(sheet)["removedHitPoints"] == start["removedHitPoints"], SLOW)


FIRST_READS = 4
LOOKS = 12  # a sheet asked for again this many times, until a copy is as new as the newest seen
PATIENCE = SLOW  # seconds a read between checks goes on asking, as long as a check would
_newest: dict[str, float] = {}  # each sheet's newest copy seen this run, by D&D Beyond's own date
_checking = [False]  # inside `Table.expect`, which asks again on its own clock


def stamp(d: dict) -> float:
    """When D&D Beyond says this copy of a sheet was last changed, to the millisecond (some answers say more)."""
    from datetime import datetime

    if not d.get("dateModified"):
        return 0.0
    at = datetime.fromisoformat(d["dateModified"])
    return at.replace(microsecond=at.microsecond // 1000 * 1000).timestamp()


def record_of(page: Page, ddb_id: int) -> dict:
    """A sheet's record read from any D&D Beyond page, for when the sheet itself is closed. For minutes after a change
    D&D Beyond's servers answer with the sheet as it is or as it was, turn about, each copy with its own `dateModified`
    (Dec 24: 5 of 12 reads were four minutes old): a copy older than one already seen is asked for again, and the first
    look at a sheet is the newest of FIRST_READS. Only older copies in LOOKS reads is no answer at all to a check, which
    looks again until its time is up; a read between checks has nothing to look again for it, so it goes on for PATIENCE
    (Dec 24: two runs were stopped by a few seconds of old copies)."""
    url = f"https://character-service.dndbeyond.com/character/v5/character/{ddb_id}?includeCustomItems=true"
    key, got = str(ddb_id), None
    seen = _newest.get(key)
    n, start = 0, time.time()
    while n < FIRST_READS if seen is None else got is None or stamp(got) < seen:
        if seen is not None and n >= LOOKS and (_checking[0] or time.time() - start >= PATIENCE):
            raise RuntimeError(f"D&D Beyond answered only with older copies of sheet {ddb_id}")
        if n and seen is not None:
            page.wait_for_timeout(300)
        d = page.evaluate(READ, url)["data"]
        got = d if got is None or stamp(d) >= stamp(got) else got
        n += 1
    _newest[key] = max(stamp(got), seen or 0.0)
    return got


def cid_of(page: Page) -> str:
    return page.url.split("/characters/")[1].split("/")[0]


def sheet_tab(page: Page, cid: str, tab: str) -> None:
    """The character's Sheet on one of its tabs (Spells, Items), as a player opens it."""
    page.goto(f"{SITE}/characters/{cid}", wait_until="domcontentloaded")
    t = page.locator(f'[data-tab="{tab}"]:visible').first
    t.wait_for(timeout=15000)
    if t.get_attribute("aria-selected") != "true":
        t.click(timeout=8000)


def prepared(data: dict) -> set[str]:
    return {sp["definition"]["name"] for cs in data.get("classSpells") or [] for sp in cs.get("spells") or [] if sp.get("prepared")}


WIN = ".peek.open [data-change]"  # (Change spells and Change forms: app/choosing.py, Nov 16)


def change_window(page: Page, cid: str, tab: str, opener: str) -> None:
    """Sheet › Spells' Change spells, or Sheet › Wild Shape's Change forms, open on All (a view is kept per browser)."""
    sheet_tab(page, cid, tab)
    page.locator(f"{opener}:visible").first.click(timeout=8000)
    page.locator(f'{WIN} [data-chg-ask] [data-chg-occ="look"]').click(timeout=15000)  # (from Sheet it asks why first; Nov 16)
    page.wait_for_selector(f"{WIN} [data-pick-row]:not([data-ls-out])", timeout=15000)  # (a row of another class's tab is out of the list)
    page.locator(f'{WIN} [data-ls-view="all"]').first.click(timeout=8000)


def pick(page: Page, row: str) -> None:
    """A row's button: Prepare or Unprepare, Learn or Let go."""
    page.locator(f"{WIN} {row} [data-pick-act]").first.click(timeout=8000)


def make_changes(page: Page) -> None:
    page.locator(".peek.open [data-chg-make]").first.click(timeout=8000)


def prepare_these(page: Page, cid: str, names: list[str]) -> None:
    """Sheet › Spells › Change spells: each of `names` prepared or unprepared, those prepared first (the count is held, as
    D&D Beyond holds it), then Make."""
    change_window(page, cid, "t-spells", "[data-change-spells]")
    row = lambda n: f'[data-pick-row]:not([data-ls-out])[data-pick-list$=":spells"][data-label="{n}"]'
    for n in sorted(names, key=lambda n: page.locator(f"{WIN} {row(n)}").first.get_attribute("data-on") != "1"):
        pick(page, row(n))
    make_changes(page)
    page.wait_for_timeout(2500)
    page.keyboard.press("Escape")


def prepare(t: Table, seat: str = "player2") -> None:
    """Prepare spells (extension 0.9.8; the Change spells window since Nov 16): one spell prepared and one dropped in
    askdnd's window reach D&D Beyond; then both put back the same way."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, start = cid_of(page), prepared(record(sheet))
    change_window(page, cid, "t-spells", "[data-change-spells]")
    add = page.locator(f'{WIN} [data-pick-row]:not([data-ls-out])[data-pick-list$=":spells"][data-on=""]:not([data-always])').first.get_attribute("data-label")
    drop = page.locator(f'{WIN} [data-pick-row]:not([data-ls-out])[data-pick-list$=":spells"][data-on="1"]:not([data-always])').first.get_attribute("data-label")
    page.keyboard.press("Escape")
    print(f"  prepare {add}, drop {drop}", flush=True)
    prepare_these(page, cid, [add, drop])
    t.expect(f"D&D Beyond has {add} prepared and {drop} not", lambda: (lambda p: add in p and drop not in p)(prepared(record(sheet))), SLOW)
    page.wait_for_timeout(1500)
    prepare_these(page, cid, [add, drop])
    t.back("and both back as they were", lambda: prepared(record(sheet)) == start, SLOW)


def how_many(data: dict, name: str) -> int:
    return sum(i["quantity"] for i in data["inventory"] if i["definition"]["name"] == name)


def give_one(page: Page, cid: str, iid: int, to: str) -> None:
    """An item's panel › Give, to the character named `to`, once askdnd's copy of the sheet shows the item."""
    for _ in range(10):
        sheet_tab(page, cid, "t-items")
        link = page.locator(f'[data-panel-url*="ref=item%3A{iid}"]:visible')
        if link.count():
            break
        page.wait_for_timeout(3000)
    link.first.click(timeout=8000)
    page.wait_for_selector(".peek.open .peek-body", timeout=8000)
    page.locator('.peek.open [data-use-url$="/give"]').first.click(timeout=8000)
    page.wait_for_selector("[data-use-go]", timeout=8000)
    pick = page.locator('select[name="receiver"]').first
    label = next(o for o in pick.locator("option").all_inner_texts() if o.startswith(to))
    pick.select_option(label=label)
    page.locator("[data-use-go]").first.click()
    page.wait_for_timeout(2500)
    page.keyboard.press("Escape")


def give(t: Table, seat: str = "player2", other: str = "player3") -> None:
    """Give (extension 0.9.8): a Potion of Healing handed to another character at the table comes off one sheet and onto
    the other, and is given back the same way. D&D Beyond can't move an item, so each side gets a fresh row: the run
    puts the giver's rows back as one."""
    sheet, theirs = t.sheet(seat), t.sheet(other)
    have = stock(sheet)
    page, them = t.battle(seat), t.battle(other)
    connects(t, page, them)
    name, potion = "Potion of Healing", have["Potion of Healing"]["id"]
    mine0, theirs0 = how_many(record(sheet), name), how_many(record(theirs), name)
    name_of = lambda pg: pg.locator(".char-name h1").first.inner_text().split("\n")[0].strip()  # (askdnd's name, as the list says it)
    give_one(page, cid_of(page), potion, name_of(them))
    t.expect("one fewer on the giver's sheet", lambda: how_many(record(sheet), name) == mine0 - 1, SLOW)
    t.expect("and one more on the other", lambda: how_many(record(theirs), name) == theirs0 + 1, SLOW)
    page.wait_for_timeout(1500)
    new = max(i["id"] for i in record(theirs)["inventory"] if i["definition"]["name"] == name)
    give_one(them, cid_of(them), new, name_of(page))
    t.back("given back: the giver has as many as before", lambda: how_many(record(sheet), name) == mine0, SLOW)
    t.back("and the other as many as before", lambda: how_many(record(theirs), name) == theirs0, SLOW)
    rows = [i for i in record(sheet)["inventory"] if i["definition"]["name"] == name]
    extra = [i["id"] for i in rows if i["id"] != potion]
    if extra:  # (the giver's fresh row folded back into the first)
        print("  tidying the giver's rows:", sheet.evaluate(TIDYING, [SHEETS[seat], [["PUT", "inventory/item/quantity", {"id": potion, "quantity": mine0}],
                                                                                    *[["DELETE", "inventory/item", {"id": x, "removeContainerContents": False}] for x in extra]]]), flush=True)


def browse(page: Page, cid: str, search: str) -> None:
    """The item browser on a character's Sheet › Items (Add item, or the DM's Give loot), with + pressed on the one item
    the search finds."""
    sheet_tab(page, cid, "t-items")
    page.locator("button[data-modal-url*='/items/browse']:visible").first.click(timeout=8000)
    page.locator(".peek.open [data-ib] [data-ls-row]").first.wait_for(timeout=15000)
    page.fill("[data-ib] [data-ls-search]", search)
    page.locator(f'[data-ib] [data-ls-row][data-label="{search}"]').first.locator("[data-ib-add]").click()


def take_off(t: Table, seat: str, sheet: Page, start: dict, name: str) -> bool:
    """The rows of `name` that `start` didn't have, off D&D Beyond, and waited for: a copy from before still lists them.
    True when there were any."""
    left = lambda: [i["id"] for i in record(sheet)["inventory"] if i["definition"]["name"] == name and i["id"] not in {x["id"] for x in start["inventory"]}]
    if added := left():
        print(f"  taking the {name} off:", sheet.evaluate(TIDYING, [SHEETS[seat], [["DELETE", "inventory/item", {"id": x, "removeContainerContents": False}] for x in added]]), flush=True)
        until = time.time() + 30
        while time.time() < until and any(left() for _ in range(STEADY)):
            sheet.wait_for_timeout(1000)
    return bool(added)


def remove_used(t: Table, seat: str = "player2") -> None:
    """Remove (issue 440): a potion added from askdnd, drunk there, stays on D&D Beyond with its one use spent; askdnd's
    panel then offers Remove, which takes that row, and nothing else, off D&D Beyond's sheet."""
    name = "Potion of Climbing"
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, start = cid_of(page), record(sheet)
    # (the seat's sheet has none of its own: one there came late from an earlier try, and comes off with this one's)
    potion = {i["definition"]["id"] for i in start["inventory"] if i["definition"]["name"] == name}
    start["inventory"] = [i for i in start["inventory"] if i["definition"]["name"] != name]
    if take_off(t, seat, sheet, start, name) and (given := (t.found.get(seat) or {}).get("modifiers")):
        # (what part 1 found stays as it was but for what the leftover gave, gone with it as it should be: issue 482)
        given["item"] = [m for m in given.get("item") or [] if m.get("componentId") not in potion]
    old = {i["id"] for i in start["inventory"]}
    mine = lambda: [i for i in record(sheet)["inventory"] if i["definition"]["name"] == name and i["id"] not in old]
    try:
        browse(page, cid, name)
        page.click("[data-ib-go]", timeout=8000)
        if not t.expect("the potion added in askdnd is on D&D Beyond", lambda: len(mine()) == 1, SLOW):
            return
        iid = mine()[0]["id"]
        for _ in range(10):  # (until askdnd's copy of the sheet has it)
            sheet_tab(page, cid, "t-items")
            if page.locator(f'[data-panel-url*="ref=item%3A{iid}"]:visible').count():
                break
            page.wait_for_timeout(3000)
        item_panel(page, cid, iid)
        t.expect("a full potion offers no Remove", lambda: page.locator(".peek.open [data-item-remove]").count() == 0, 3)
        go(page, bonus_use(page, cid, iid))
        page.locator("[data-use-go]").first.click()
        spent = lambda i: (i.get("limitedUse") or {}).get("numberUsed") or not i["quantity"]
        t.expect("drunk: D&D Beyond marks it used", lambda: [bool(spent(i)) for i in mine()] == [True], SLOW)
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")

        def button():
            item_panel(page, cid, iid)
            return page.locator(".peek.open [data-item-remove]").first
        if not offered(t, page, button, "[data-use-go]", "used up: askdnd offers Remove"):
            return
        page.locator("[data-use-go]:visible").first.click()
        t.expect("Remove takes it off D&D Beyond", lambda: not mine(), SLOW)
        t.expect("and nothing else", lambda: {i["id"] for i in record(sheet)["inventory"]} == old, SLOW)
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")
    finally:
        take_off(t, seat, sheet, start, name)


def worth(d: dict) -> int:
    """A sheet's coins, in copper."""
    c = d.get("currencies") or {}
    return sum((c.get(k) or 0) * v for k, v in {"cp": 1, "sp": 10, "ep": 50, "gp": 100, "pp": 1000}.items())


def loot(t: Table, seat: str = "player2") -> None:
    """Give loot (the DM, in the item browser): a Torch from D&D Beyond's 2024 items and 1 gp land on a player's sheet;
    then taken off."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, start = cid_of(page), record(sheet)
    gp = lambda d: (d.get("currencies") or {}).get("gp") or 0
    dm = t.page("dm", f"{SITE}/characters/{cid}")
    browse(dm, cid, "Torch")
    dm.fill("[data-ib-amount]", "1")
    dm.click("[data-ib-go]", timeout=8000)
    t.expect("a Torch reaches the sheet", lambda: how_many(record(sheet), "Torch") == how_many(start, "Torch") + 1, SLOW)
    t.expect("and 1 gp", lambda: gp(record(sheet)) == gp(start) + 1, SLOW)
    dm.wait_for_timeout(1500)
    take_off(t, seat, sheet, start, "Torch")
    sheet_tab(page, cid, "t-items")
    go(page, page.locator('[data-use-url$="/coins"]:visible').first)
    page.locator('.roll-win input[name="amount"]').first.fill("1")
    page.locator('[data-use-go][data-to="spend"]').first.click()
    t.expect("the gp spent again", lambda: gp(record(sheet)) == gp(start), SLOW)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")


def add_item(t: Table, seat: str = "player2") -> None:
    """Add item (the player, in the item browser): a Torch bought for 1 sp from the purse lands on the sheet and the
    coins go down by 1 sp; then the Torch is taken off and the purse put back as it was."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, start = cid_of(page), record(sheet)
    browse(page, cid, "Torch")
    page.fill("[data-ib-pay]", "1 sp")
    page.click("[data-ib-go]", timeout=8000)
    t.expect("a Torch reaches the sheet", lambda: how_many(record(sheet), "Torch") == how_many(start, "Torch") + 1, SLOW)
    t.expect("and 1 sp comes off the purse", lambda: worth(record(sheet)) == worth(start) - 10, SLOW)
    page.wait_for_timeout(1500)
    take_off(t, seat, sheet, start, "Torch")
    coins0 = start.get("currencies") or {}
    print("  the purse put back:", sheet.evaluate(TIDYING, [SHEETS[seat], [["PUT", f"inventory/currency/{w}", {"amount": coins0.get(k) or 0}]
                                                                         for k, w in {"cp": "copper", "sp": "silver", "ep": "electrum", "gp": "gold", "pp": "platinum"}.items()]]), flush=True)


def wild_shape(t: Table, seat: str = "player4", twin_key: str = "") -> None:
    """Wild Shape (Levi, Druid 6; or a twin's, Cole's Moon forms): Shift into a form on Battle spends a Wild Shape use and
    gives the form's Temporary Hit Points on D&D Beyond, and Battle shows the form; Undo puts back the use, the Temporary
    Hit Points and the form."""
    ddb = TWINS[twin_key][1] if twin_key else None
    sheet = t.sheet(seat, ddb=ddb)
    page = t.battle_of(seat, TWINS[twin_key][2]) if twin_key else t.battle(seat)
    connects(t, page)
    if page.locator(".ws-form").count():  # (left in a form by something earlier, Nov 5: the run's Undo then put that form
        go(page, page.locator('.ws-chip[data-use-url$="/wild-shape"]:visible').first)  # back, and the runs after it failed;
        page.locator('[data-use-go][data-to="leave"]').first.click(timeout=8000)  # Leave is askdnd's alone)
        page.goto(page.url, wait_until="domcontentloaded")
        print("  was in a form: left it first", flush=True)
    before = record(sheet)
    form = page.locator('.ws-chip[data-use-url*="wild-shape?form="]:visible').first
    name = form.inner_text().strip()
    print("  form:", name, flush=True)
    go(page, form)
    page.locator('[data-use-go][data-to="shift"]').first.click(timeout=8000)
    changed(t, sheet, before, "the use and the Temporary Hit Points land on D&D Beyond")
    t.expect("both of them", lambda: len(steady(changes(before, record(sheet)))) >= 2, SLOW)
    t.expect(f"Battle is drawn as the {name}", lambda: page.locator(".ws-form").count() > 0, 15)
    if not undo(page):
        page.goto(page.url, wait_until="domcontentloaded")
        go(page, page.locator('.ws-chip[data-use-url$="/wild-shape"]:visible').first)  # (Normal: Leave)
        page.locator('[data-use-go][data-to="leave"]').first.click(timeout=8000)
        print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [ddb or SHEETS[seat], [
            ["PUT", "life/hp/damage-taken", {"removedHitPoints": before.get("removedHitPoints") or 0, "temporaryHitPoints": before.get("temporaryHitPoints") or 0}]]]), flush=True)
        give_back(t, page, "ws")
    undone(t, sheet, before, "Undo puts the use and the Temporary Hit Points back on D&D Beyond")
    page.goto(page.url, wait_until="domcontentloaded")
    t.expect("and Battle is the druid again", lambda: page.locator(".ws-form").count() == 0, 15)


def forms_known(d: dict) -> dict:
    """A sheet's known Wild Shape forms (group 13), by monster id: its creature id."""
    return {str((c.get("definition") or {}).get("id")): c["id"] for c in d.get("creatures") or [] if c.get("groupId") == 13}


def wild_shape_forms(t: Table, seat: str = "player4") -> None:
    """Change a Wild Shape form (roadmap step 5, Nov 15; Levi, Druid 6; the Change forms window since Nov 16): one known
    form let go and another learned, made on D&D Beyond with its own requests (a creature in group 13 deleted and
    added); Undo puts both back. Anything left over is put back as found."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, before = cid_of(page), forms_known(record(sheet))
    change_window(page, cid, "t-forms", "[data-change-forms]")
    out = page.locator(f'{WIN} [data-pick-row][data-base="1"]:has([data-pick-act])').first
    out_mid = out.get_attribute("data-pick").split("|")[1]
    out.locator("[data-pick-act]").click(timeout=8000)
    into = page.locator(f'{WIN} [data-pick-row]:not([data-base="1"]):has([data-pick-act]:not([disabled]))').first
    in_mid = into.get_attribute("data-pick").split("|")[1]
    into.locator("[data-pick-act]").click(timeout=8000)
    print(f"  let go of {out_mid}, learn {in_mid}", flush=True)
    make_changes(page)
    t.expect("the form let go of is gone from D&D Beyond", lambda: out_mid not in forms_known(record(sheet)), SLOW)
    t.expect("and the new one is known there", lambda: in_mid in forms_known(record(sheet)), SLOW)
    page.wait_for_timeout(1500)
    if undo(page):
        t.expect("Undo lets the new one go", lambda: in_mid not in forms_known(record(sheet)), SLOW)
        t.expect("and knows the first again", lambda: out_mid in forms_known(record(sheet)), SLOW)
    now = forms_known(record(sheet))
    tidy = [["DELETE", "creature", {"id": now[m]}] for m in now if m not in before]
    tidy += [["POST", "creature", {"groupId": 13, "monsterId": int(m), "names": [None]}] for m in before if m not in now]
    if tidy:
        print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [SHEETS[seat], tidy]), flush=True)


def spells_on(d: dict) -> dict:
    """A sheet's spells on each class's list: {entry id: the request body that adds or removes it}."""
    return {str(s.get("id")): {"characterClassId": cs.get("characterClassId"), "spellId": (s.get("definition") or {}).get("id"),
                               "id": s.get("id"), "entityTypeId": s.get("entityTypeId")}
            for cs in d.get("classSpells") or [] for s in cs.get("spells") or []}


def names_on(d: dict) -> set[str]:
    """The names of a sheet's spells on its classes' lists."""
    return {(s.get("definition") or {}).get("name") for cs in d.get("classSpells") or [] for s in cs.get("spells") or []}


def learn_spells(t: Table, seat: str = "player4") -> None:
    """A cantrip swapped (roadmap step 5, Nov 15; Levi, Druid / Warlock; the Change spells window since Nov 16): one
    cantrip let go and another learned, made on D&D Beyond with its own Manage Spells requests (DELETE and POST spell);
    Undo puts both back. Anything left over is put back as found."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    cid, before = cid_of(page), spells_on(record(sheet))
    change_window(page, cid, "t-spells", "[data-change-spells]")
    out = page.locator(f'{WIN} [data-pick-row]:not([data-ls-out])[data-pick-list$=":cantrips"][data-base="1"]:has([data-pick-act])').first
    out_id = out.get_attribute("data-label")
    out.locator("[data-pick-act]").click(timeout=8000)
    into = page.locator(f'{WIN} [data-pick-row]:not([data-ls-out])[data-pick-list$=":cantrips"]:not([data-base="1"]):has([data-pick-act]:not([disabled]))').first
    in_id = into.get_attribute("data-label")
    into.locator("[data-pick-act]").click(timeout=8000)
    print(f"  let go of {out_id}, learn {in_id}", flush=True)
    make_changes(page)
    t.expect("the spell let go of is gone from D&D Beyond", lambda: out_id not in names_on(record(sheet)), SLOW)
    t.expect("and the new one is on the class's list there", lambda: in_id in names_on(record(sheet)), SLOW)
    page.wait_for_timeout(1500)
    if undo(page):
        t.expect("Undo lets the new one go", lambda: in_id not in names_on(record(sheet)), SLOW)
        t.expect("and learns the first again", lambda: out_id in names_on(record(sheet)), SLOW)
    now = spells_on(record(sheet))
    tidy = [["DELETE", "spell", now[e]] for e in now if e not in before]
    tidy += [["POST", "spell", before[e]] for e in before if e not in now]
    if tidy:
        print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [SHEETS[seat], tidy]), flush=True)


def spellbook_copy(t: Table, seat: str = "player3") -> None:
    """A spell copied into a Wizard's spellbook (Roadmap item 19 step 206; Trah (twin), Wizard 7, on player3's account):
    Change spells' Spellbook list, Copy in, Pay 50 GP a level from the purse, Make: the spell is on the Wizard's list on
    D&D Beyond and the gold is gone from the coins carried; Undo takes it out again and gives the gold back. Anything
    left over is put back as found."""
    _, ddb, name, _ = TWINS["trah-twin"]
    sheet = t.sheet(seat, ddb=ddb)
    page = t.battle_of(seat, name)
    connects(t, page)
    start = record(sheet)
    cid, before = cid_of(page), spells_on(start)
    change_window(page, cid, "t-spells", "[data-change-spells]")
    into = page.locator(f'{WIN} [data-pick-row]:not([data-ls-out])[data-pick-list$=":book"]:has([data-pick-act]:not([disabled]))').first
    in_id, level = into.get_attribute("data-label"), int(into.get_attribute("data-level") or 0)
    into.locator("[data-pick-act]").click(timeout=8000)
    cost = 50 * level * 100  # (in copper)
    paying = worth(start) >= cost  # (a twin with too little gold copies it in without paying)
    tick = page.locator(f"{WIN} [data-chg-paying]")
    t.expect(f"the window offers to pay {cost // 100} gp", lambda: tick.is_visible(), 10)
    if not paying:
        tick.uncheck(timeout=3000)
    print(f"  copy {in_id} (level {level}) into the spellbook, {'paying' if paying else 'not paying'} {cost // 100} gp", flush=True)
    make_changes(page)
    t.expect("the copied spell is on the Wizard's list on D&D Beyond", lambda: in_id in names_on(record(sheet)), SLOW)
    if paying:
        t.expect(f"{cost // 100} gp is gone from the coins carried", lambda: worth(record(sheet)) == worth(start) - cost, SLOW)
    page.wait_for_timeout(1500)
    if undo(page):
        t.expect("Undo takes it out of the spellbook again", lambda: in_id not in names_on(record(sheet)), SLOW)
        if paying:
            t.expect("and gives the gold back", lambda: worth(record(sheet)) == worth(start), SLOW)
    end = record(sheet)
    now = spells_on(end)
    tidy = [["DELETE", "spell", now[e]] for e in now if e not in before]
    tidy += [["POST", "spell", before[e]] for e in before if e not in now]
    was, left = start.get("currencies") or {}, end.get("currencies") or {}  # (the gold too, when the card's Undo had gone)
    tidy += [["PUT", f"inventory/currency/{name}", {"amount": was.get(c) or 0}] for c, name in COIN_NAMES.items() if (was.get(c) or 0) != (left.get(c) or 0)]
    if tidy:
        print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [ddb, tidy]), flush=True)


COIN_NAMES = {"cp": "copper", "sp": "silver", "ep": "electrum", "gp": "gold", "pp": "platinum"}  # (D&D Beyond's coin requests)


def pact_used(d: dict) -> int:
    return sum(x.get("used") or 0 for x in d.get("pactMagic") or [])


def slots_used(d: dict) -> int:
    return sum(x.get("used") or 0 for x in d.get("spellSlots") or [])


def ws_used(d: dict) -> int:
    """Wild Shape's uses spent, on D&D Beyond's sheet."""
    return sum((a.get("limitedUse") or {}).get("numberUsed") or 0 for a in (d.get("actions") or {}).get("class") or [] if a.get("name") == "Wild Shape")


def cast_as(page: Page, spell: str, kind: str) -> None:
    """The Spell Book, then `spell` cast with a slot of this kind ("pact" or "slot"), the lowest one."""
    page.locator(".spellbook-btn").first.click(timeout=8000)
    go(page, page.locator(f'.ls-row[data-ref="spell:{spell}"] [data-use-url*="/cast?"]').first)
    ways = page.locator('select[name="way"] option')
    values = [ways.nth(i).get_attribute("value") for i in range(ways.count())]
    print(f"  {spell} can be cast:", page.locator('select[name="way"] option').all_inner_texts(), flush=True)
    page.locator('select[name="way"]').first.select_option(next(v for v in values if v.startswith(kind + ":")))
    page.locator("[data-use-go]").first.click(timeout=8000)


def give_back(t: Table, page: Page, field: str) -> None:
    """A slot or a use given back from its count window (Use one and Give one back): "pact", "slot", or "ws" for Wild
    Shape's pips, once askdnd's window offers it back (`offered`)."""
    page.goto(page.url, wait_until="domcontentloaded")
    opener = ".ws-label .pips-go:visible" if field == "ws" else f'[data-use-url*="field={field}"]:visible'
    if offered(t, page, lambda: page.locator(opener).first, BACK, f"askdnd's window offers the {field} back"):
        page.locator(f"{BACK}:visible").first.click(timeout=8000)
        page.wait_for_timeout(1500)


def pact_cast(t: Table, seat: str = "player4") -> None:
    """Pact Magic (Levi, Warlock 2): Hex cast with a Pact slot spends the Pact slot on D&D Beyond, not a Druid slot; Undo
    gives it back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    cast_as(page, "Hex", "pact")
    t.expect("a Pact slot is spent on D&D Beyond", lambda: pact_used(record(sheet)) == pact_used(before) + 1, SLOW)
    t.expect("and no Druid slot", lambda: slots_used(record(sheet)) == slots_used(before), 5)
    if not undo(page):
        give_back(t, page, "pact")
    undone(t, sheet, before, "Undo gives the Pact slot back on D&D Beyond")


def cross_cast(t: Table, seat: str = "player4") -> None:
    """Two kinds of spellcasting (2024 multiclassing): Levi's Druid spell Entangle cast with a Pact slot spends the Pact
    slot, and the Warlock's Hex cast with a Druid slot spends the Druid slot; both put back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    cast_as(page, "Entangle", "pact")
    t.expect("Entangle spends a Pact slot on D&D Beyond", lambda: pact_used(record(sheet)) == pact_used(before) + 1, SLOW)
    t.expect("and no Druid slot", lambda: slots_used(record(sheet)) == slots_used(before), 5)
    if not undo(page):
        give_back(t, page, "pact")
    undone(t, sheet, before, "and Undo gives it back", SLOW)
    page.goto(page.url, wait_until="domcontentloaded")
    cast_as(page, "Hex", "slot")
    t.expect("Hex spends a Druid slot on D&D Beyond", lambda: slots_used(record(sheet)) == slots_used(before) + 1, SLOW)
    t.expect("and no Pact slot", lambda: pact_used(record(sheet)) == pact_used(before), 5)
    if not undo(page):
        give_back(t, page, "slot")
    undone(t, sheet, before, "and Undo gives it back", SLOW)


def short_rest(t: Table, seat: str = "player4") -> None:
    """A Short Rest for a Druid / Warlock: the Pact slot and one Wild Shape use come back on D&D Beyond, a Druid slot
    doesn't (2024 rules). The Druid slot is then given back by hand."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    cast_as(page, "Hex", "pact")
    t.expect("a Pact slot spent", lambda: pact_used(record(sheet)) == pact_used(before) + 1, SLOW)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")
    cast_as(page, "Entangle", "slot")
    t.expect("a Druid slot spent", lambda: slots_used(record(sheet)) == slots_used(before) + 1, SLOW)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")
    go(page, page.locator(".ws-label .pips-go:visible").first)
    page.locator('[data-use-go][data-to="use"]').first.click(timeout=8000)
    t.expect("a Wild Shape use spent", lambda: ws_used(record(sheet)) == ws_used(before) + 1, SLOW)
    page.wait_for_timeout(1500)
    page.goto(page.url, wait_until="domcontentloaded")
    rest_window(page, "short")
    page.locator("[data-use-go]").first.click(timeout=8000)
    t.expect("the Short Rest gives the Pact slot back on D&D Beyond", lambda: pact_used(record(sheet)) == pact_used(before), SLOW)
    t.expect("and the Wild Shape use", lambda: ws_used(record(sheet)) == ws_used(before), 15)
    t.expect("but not the Druid slot", lambda: slots_used(record(sheet)) == slots_used(before) + 1, 5)
    page.wait_for_timeout(2500)
    page.keyboard.press("Escape")
    give_back(t, page, "slot")
    undone(t, sheet, before, "the Druid slot given back: the sheet as it was", SLOW)


def in_form(t: Table, seat: str = "player4") -> None:
    """In a form (Levi, Druid 6, no Beast Spells): Cast says the form can't cast spells, and Leave ends the form and keeps
    the leftover Temporary Hit Points on D&D Beyond. Then the use and the Temporary Hit Points are put back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    go(page, page.locator('.ws-chip[data-use-url*="wild-shape?form="]:visible').first)
    page.locator('[data-use-go][data-to="shift"]').first.click(timeout=8000)
    t.expect("the form's Temporary Hit Points on D&D Beyond", lambda: (record(sheet).get("temporaryHitPoints") or 0) > (before.get("temporaryHitPoints") or 0), SLOW)
    page.wait_for_timeout(2500)
    page.goto(page.url, wait_until="domcontentloaded")
    temp = record(sheet).get("temporaryHitPoints")
    page.locator(".spellbook-btn").first.click(timeout=8000)
    go(page, page.locator('.ls-row[data-ref="spell:Entangle"] [data-use-url*="/cast?"]').first)
    t.expect("Cast says the form can't cast spells", lambda: "can't cast spells" in page.locator(".roll-win .shift-warn").first.inner_text(), 10)
    page.locator(".rp-x").first.click()
    page.goto(page.url, wait_until="domcontentloaded")
    go(page, page.locator('.ws-chip[data-use-url$="/wild-shape"]:visible').first)
    page.locator('[data-use-go][data-to="leave"]').first.click(timeout=8000)
    page.wait_for_timeout(2500)
    page.goto(page.url, wait_until="domcontentloaded")
    t.expect("Leave ends the form", lambda: page.locator(".ws-form").count() == 0, 15)
    t.expect("and the Temporary Hit Points stay on D&D Beyond", lambda: record(sheet).get("temporaryHitPoints") == temp, 10)
    print("  put back on D&D Beyond:", sheet.evaluate(TIDYING, [SHEETS[seat], [
        ["PUT", "life/hp/damage-taken", {"removedHitPoints": before.get("removedHitPoints") or 0, "temporaryHitPoints": before.get("temporaryHitPoints") or 0}]]]), flush=True)
    give_back(t, page, "ws")
    undone(t, sheet, before, "the use and the Temporary Hit Points put back", SLOW)


def creature_hp(t: Table, seat: str = "player3") -> None:
    """Your creatures, slice 2 (extension 0.10.0): Vi's Homunculus. Set D&D Beyond's maximum to the rule's, then damage
    and healing from askdnd land on its Extras; then its damage and maximum are put back as they were."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = record(sheet)
    c = next(x for x in before["creatures"] if x.get("groupId") == 12)
    mine = lambda d: next(x for x in d["creatures"] if x["id"] == c["id"])
    most = lambda d: next((v["value"] for v in d.get("characterValues") or [] if v.get("typeId") == 43 and str(v.get("valueId")) == str(c["id"])), None)
    page.goto(page.url.split("?")[0] + f"?creature={c['id']}", wait_until="domcontentloaded")
    fix = page.locator('button[hx-post$="/max"]')
    if fix.count():
        fix.first.click(timeout=8000)
        t.expect("D&D Beyond's maximum is set to the rule's", lambda: (most(record(sheet)) or 0) > 1, SLOW)
        page.wait_for_timeout(1500)
        page.goto(page.url, wait_until="domcontentloaded")
    waiting = page.locator(".cr-fix b")
    if waiting.count() >= 2:  # (Nov 5: askdnd sets the rule's maximum on D&D Beyond once; one taken off since, it leaves,
        rule = int(waiting.nth(1).inner_text())  # and − and + wait: the run starts with it there, as askdnd keeps it)
        key = {"typeId": 43, "valueId": str(c["id"]), "valueTypeId": str(c["entityTypeId"]), "contextId": None, "contextTypeId": None}
        print("  its maximum set to the rule's first:", sheet.evaluate(TIDYING, [SHEETS[seat], [["PUT", "custom/value", {**key, "value": rule, "notes": None}]]]), flush=True)
        t.expect("D&D Beyond's maximum is the rule's", lambda: most(record(sheet)) == rule, SLOW)
        sheet.reload(wait_until="domcontentloaded")  # (askdnd reads the sheet as it opens: its copy has the maximum then)
        t.expect("askdnd's copy has it: − and + are back", lambda: page.goto(page.url, wait_until="domcontentloaded") and page.locator(".cr-fix").count() == 0, SLOW)
        before = record(sheet)
    for to, want in (("damage", (c.get("removedHitPoints") or 0) + 3), ("heal", c.get("removedHitPoints") or 0)):
        page.locator(".cr-hp-pop > summary").first.click(timeout=8000)
        page.fill(".cr-hp-form input[name=amount]", "3")
        page.locator(f'.cr-hp-form button[value="{to}"]').click(timeout=8000)
        t.expect(f"its {to} lands on D&D Beyond", lambda w=want: (mine(record(sheet)).get("removedHitPoints") or 0) == w, SLOW)
        page.wait_for_timeout(1500)
        page.goto(page.url, wait_until="domcontentloaded")
    if most(before) != most(record(sheet)):
        key = {"typeId": 43, "valueId": str(c["id"]), "valueTypeId": str(c["entityTypeId"]), "contextId": None, "contextTypeId": None}
        print("  its maximum put back:", sheet.evaluate(TIDYING, [SHEETS[seat], [["DELETE", "custom/value", key]] if not most(before)
                                                                 else [["PUT", "custom/value", {**key, "value": most(before), "notes": None}]]]), flush=True)


def creature_of(d: dict, cid: int) -> dict:
    return next(c for c in d["creatures"] if c["id"] == cid)


def owl_as(d: dict, oid: int) -> tuple:
    """What askdnd keeps in step for a familiar form: switched on, its name, its creature type (character value 44)."""
    c = creature_of(d, oid)
    kind = next((v.get("value") for v in d.get("characterValues") or [] if v.get("typeId") == 44 and str(v.get("valueId")) == str(oid)), None)
    return c["isActive"], c["name"], kind


def caught_up(t: Table, page: Page, sheet: Page, oid: int) -> None:
    """Through the DM, askdnd reads D&D Beyond's public copy, which trails a change by minutes; the run before put the
    Owl back behind askdnd's back, so askdnd could still hold it as Fey and named Pip and send nothing (the nightly's
    misses, Nov 5 to 7). Waits for the public copy to show the sheet as it is, then has askdnd read it again, once
    askdnd takes a public read again: for characters.PUBLIC_TRAILS (3 minutes) after the DM's browser read the sheet
    itself, the run before's changes, askdnd keeps that read (Nov 8), so the Owl it held as Fey stayed Fey and the
    first try missed every night from Nov 9 to 12 (the retry, minutes later, passed)."""
    if not t.via_dm:
        return
    import urllib.request

    ddb = sheet.url.split("/characters/")[1].split("/")[0].split("?")[0]
    want = owl_as(record(sheet), oid)

    def public() -> tuple:
        req = urllib.request.Request(f"https://character-service.dndbeyond.com/character/v5/character/{ddb}", headers={"User-Agent": "askdnd-live-test"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return owl_as(json.load(r)["data"], oid)

    start = time.time()
    while public() != want and time.time() - start < 300:
        page.wait_for_timeout(10000)
    cid = page.url.split("/characters/")[1].split("/")[0]
    page.wait_for_timeout(max(21, 190 - (time.time() - start)) * 1000)  # (PUBLIC_TRAILS since the run before; Refresh
    #                                                                     now also reads at most every 20 seconds)
    page.request.post(f"{page.url.split('/characters/')[0]}/live/refresh/{cid}")
    page.goto(page.url, wait_until="domcontentloaded")
    print(f"  askdnd's copy caught up with D&D Beyond in {int(time.time() - start)} seconds", flush=True)


def owl_back(t: Table, sheet, seat: str, before: dict, owl: dict) -> None:
    """The familiar put back as part 1 found it, whether its run finished or stopped (issue 71, Nov 22: a try that stopped
    left the Owl switched on, the second try took that as found and put it back switched on)."""
    oid = owl["id"]
    ops = [["PUT", "creature", {"id": oid, "name": owl["name"], "description": owl["description"], "groupId": owl["groupId"]}],
           ["PUT", "creature/status", {"id": oid, "isActive": owl["isActive"]}]]
    if not any(v.get("typeId") == 44 and str(v.get("valueId")) == str(oid) for v in before.get("characterValues") or []):
        ops.append(["DELETE", "custom/value", {"typeId": 44, "valueId": str(oid), "valueTypeId": str(owl["entityTypeId"]),
                                               "contextId": None, "contextTypeId": None}])
    try:
        got = sheet.evaluate(TIDYING, [SHEETS[seat], ops])
    except Exception as e:  # (said as its own miss: what stopped the run stays the run's)
        got = type(e).__name__
    print("  put back on D&D Beyond:", got, flush=True)
    # (removing a creature type that was never set answers 400, as when a run stopped before the cast: nothing to put back)
    if not isinstance(got, list) or any(code != 200 and not (op[0] == "DELETE" and code == 400) for op, code in zip(ops, got)):
        t.note(False, f"put back {seat}'s familiar ({got})")


def familiar(t: Table, seat: str = "player4") -> None:
    """A familiar kept in step (Nov 4, extension 0.11.0; Levi's Owl): Find Familiar cast in askdnd as a Ritual, named Pip
    and made Fey, switches the Owl on on D&D Beyond with its creature type and name; sent to the pocket dimension it's
    switched off, brought back it's on, dismissed it's off; then D&D Beyond is put back as found. askdnd keeps the Owl
    as dismissed, which the next cast brings back."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    before = t.found.get(seat) or record(sheet)
    owl = next(c for c in before["creatures"] if c["groupId"] == 2)
    oid = owl["id"]
    try:
        caught_up(t, page, sheet, oid)
        page.locator(".spellbook-btn").first.click(timeout=8000)
        go(page, page.locator('.ls-row[data-ref="spell:Find Familiar"] [data-use-url*="/cast?"]').first)
        page.locator('select[name="way"]').first.select_option("ritual")
        page.locator(f'input[name="familiar"][value="{oid}"]').check()
        page.locator('input[name="kind"][value="Fey"]').check()
        page.locator('input[name="familiar_name"]').fill("Pip")
        page.locator("[data-use-go]").first.click(timeout=8000)
        t.expect("the Owl is switched on on D&D Beyond", lambda: creature_of(record(sheet), oid)["isActive"], SLOW)
        t.expect("as Fey (its creature type)", lambda: any(v.get("typeId") == 44 and str(v.get("valueId")) == str(oid) and v.get("value") == 8
                                                            for v in record(sheet).get("characterValues") or []), SLOW)
        t.expect("named Pip", lambda: creature_of(record(sheet), oid)["name"] == "Pip", SLOW)
        page.wait_for_timeout(1500)
        page.goto(f"{page.url.split('?')[0]}?creature={oid}", wait_until="domcontentloaded")
        page.locator('[data-familiar="away"]:visible').first.click(timeout=8000)
        t.expect("sent to the pocket dimension, it's switched off", lambda: not creature_of(record(sheet), oid)["isActive"], SLOW)
        page.wait_for_timeout(1500)
        page.locator('[data-familiar="here"]:visible').first.click(timeout=8000)
        t.expect("brought back, it's on again", lambda: creature_of(record(sheet), oid)["isActive"], SLOW)
        page.wait_for_timeout(1500)
        page.locator('.cr-forever > summary').first.click(timeout=8000)
        page.locator('[data-familiar="gone"]:visible').first.click(timeout=8000)
        t.expect("dismissed, it's switched off", lambda: not creature_of(record(sheet), oid)["isActive"], SLOW)
    finally:
        owl_back(t, sheet, seat, before, owl)


def wild_companion(t: Table, seat: str = "player4") -> None:
    """Wild Companion (Nov 5, Your creatures' last live run; Levi is a Druid): Find Familiar cast from a Wild Shape use
    spends the use on D&D Beyond and switches the Owl on, always Fey; Undo gives the use back and switches it off; then
    D&D Beyond is put back as found."""
    sheet = t.sheet(seat)
    page = t.battle(seat)
    connects(t, page)
    now = record(sheet)
    before = t.found.get(seat) or now  # (the uses are counted from now, the Owl put back as found)
    owl = next(c for c in before["creatures"] if c["groupId"] == 2)
    oid, used = owl["id"], ws_used(now)
    try:
        caught_up(t, page, sheet, oid)
        page.locator(".spellbook-btn").first.click(timeout=8000)
        go(page, page.locator('.ls-row[data-ref="spell:Find Familiar"] [data-use-url*="/cast?"]').first)
        page.locator('select[name="way"]').first.select_option("wild")
        page.locator(f'input[name="familiar"][value="{oid}"]').check()
        page.locator("[data-use-go]").first.click(timeout=8000)
        t.expect("a Wild Shape use is spent on D&D Beyond", lambda: ws_used(record(sheet)) == used + 1, SLOW)
        t.expect("and the Owl is switched on, as Fey", lambda: creature_of(record(sheet), oid)["isActive"] and any(
            v.get("typeId") == 44 and str(v.get("valueId")) == str(oid) and v.get("value") == 8 for v in record(sheet).get("characterValues") or []), SLOW)
        page.wait_for_timeout(1500)
        if undo(page):
            t.expect("Undo gives the Wild Shape use back", lambda: ws_used(record(sheet)) == used, SLOW)
    finally:
        owl_back(t, sheet, seat, before, owl)


def dm_backup(t: Table, seat: str = "player2") -> None:
    """DM Backup (extension 0.9.8): with a player's sheet closed, the DM's browser with a D&D Beyond page open makes
    askdnd's change on it; the pill says so, then Connected again once the sheet is back."""
    page = t.battle(seat)
    for x in [p for p in t.contexts[seat].pages if "dndbeyond.com/characters/" in p.url]:
        x.close()
    ddb = t.page("dm", "https://www.dndbeyond.com/campaigns/8224496")
    t.expect("the player's pill says through the DM", lambda: tone(page) == "via", 60)
    start = record_of(ddb, SHEETS[seat])["removedHitPoints"]
    change_hp(page, 0, 1)
    t.expect("the DM's browser makes the hit on D&D Beyond", lambda: record_of(ddb, SHEETS[seat])["removedHitPoints"] == start + 1, SLOW)
    page.wait_for_timeout(1500)
    change_hp(page, 1, 1)
    t.expect("and the healing", lambda: record_of(ddb, SHEETS[seat])["removedHitPoints"] == start, SLOW)
    t.sheet(seat)
    t.expect("the sheet open again: Connected", lambda: tone(page) == "step", 40)


CANT = "can't be reached"


def unreachable(t: Table, seat: str = "player2") -> None:
    """What you shouldn't be able to do (Brett, Nov 5): with no browser able to reach the sheet (its own closed, the DM's
    D&D Beyond pages closed), each change for D&D Beyond says so where it starts and offers no button that would be
    refused; one sent anyway is refused, and nothing reaches D&D Beyond. askdnd's own parts (effects) still work."""
    page = t.battle(seat)
    for ctx in (t.contexts[seat], t.contexts["dm"]):
        for x in [x for x in ctx.pages if "dndbeyond.com/" in x.url]:
            x.close()
    ddb = t.page(seat, "https://www.dndbeyond.com/my-characters")  # (reads the record; a player's page carries nothing)
    start = record_of(ddb, SHEETS[seat])
    cid = cid_of(page)
    if not t.expect("nothing can reach the sheet", lambda: tone(page) not in ("step", "via"), 150):
        raise RuntimeError("the sheet can still be reached: the pill says " + repr(pill(page)) + " (a sheet or the DM's D&D Beyond open in another browser?)")
    print("  pill:", pill(page), flush=True)
    page.goto(f"{SITE}/characters/{cid}/battle", wait_until="domcontentloaded")
    page.locator("details.cond-add > summary").click(timeout=8000)
    t.expect("+ Condition says so at the top", lambda: CANT in page.locator("details.cond-add .unreached").first.inner_text(timeout=3000), 8)
    chips = page.locator("details.cond-add .ls-chip")
    t.expect("D&D Beyond's conditions can't be pressed, askdnd's effects can",
             lambda: chips.first.is_disabled() and page.locator("details.cond-add .ls-chip:not([disabled])").count() > 0, 5)
    page.goto(f"{SITE}/characters/{cid}/battle", wait_until="domcontentloaded")
    mode(page, "damage")
    t.expect("the Damage window says so, and its button is off",
             lambda: CANT in page.locator(".peek.open .hp-blocked").first.inner_text(timeout=3000)
             and page.locator('.peek.open .hp-form button[type="submit"]').first.is_disabled(), 10)
    page.keyboard.press("Escape")
    page.goto(f"{SITE}/characters/{cid}/battle", wait_until="domcontentloaded")
    page.locator('[data-panel-url$="/vital/hp"]').first.click()
    page.locator('[data-use-url$="/rest?kind=short"]').first.click(timeout=8000)  # (no Take a Short Rest to wait for: that's the point)
    page.wait_for_selector(".use-said:visible", timeout=8000)
    t.expect("the Rest window says so, with no Take a Short Rest",
             lambda: CANT in page.locator(".use-said:visible").first.inner_text(timeout=3000) and page.locator("[data-use-go]:visible").count() == 0, 10)
    page.keyboard.press("Escape")
    sheet_tab(page, cid, "t-items")
    page.locator('[data-panel-url*="ref=item%3A"]:visible').first.click(timeout=8000)
    t.expect("an item's panel says so instead of Equip and the rest",
             lambda: CANT in page.locator(".peek.open .unreached").first.inner_text(timeout=3000)
             and page.locator('.peek.open button:text-is("Equip"), .peek.open button:text-is("Unequip")').count() == 0, 10)
    page.keyboard.press("Escape")
    for what, url, top in (("the item browser", "items/browse", "data-ib-said"), ("Change spells", "spells/prepare", "data-ls-rows")):
        html = unescape(page.evaluate("u => fetch(u).then(r => r.text())", f"/characters/{cid}/{url}"))  # (its "can&#39;t")
        t.expect(f"{what} says so at the top", lambda: CANT in html and html.index('class="unreached"') < html.index(top), 1)
    status = page.evaluate("""cid => fetch(`/characters/${cid}/conditions`, {method: 'POST', headers: {'HX-Request': 'true'},
        body: new URLSearchParams({name: 'Poisoned', level: '1'})}).then(r => r.status)""", cid)
    t.expect("a condition sent anyway is refused", lambda: status == 409, 1)
    page.wait_for_timeout(5000)
    after = record_of(ddb, SHEETS[seat])
    t.expect("and nothing reached D&D Beyond", lambda: after["conditions"] == start["conditions"] and after["removedHitPoints"] == start["removedHitPoints"], 1)
    t.sheet(seat)
    t.expect("the sheet open again: Connected", lambda: tone(page) == "step", 40)
    page.goto(f"{SITE}/characters/{cid}/battle", wait_until="domcontentloaded")
    page.locator("details.cond-add > summary").click(timeout=8000)
    t.expect("and + Condition offers them again", lambda: page.locator("details.cond-add .unreached").count() == 0 and not chips.first.is_disabled(), 10)


# The twins and the classes nobody at the table plays (Brett, Nov 5; docs/testing-setup.md): each on its seat's D&D
# Beyond account, in VTT test, played there by its seat's account. run name: (seat, D&D Beyond id, its name in askdnd,
# what it spends: a resource on Battle's Resources row, "" for none). No Name's and Trah's twins are one line each.
TWINS = {
    "cole-twin": ("player2", 173216268, "Cole (twin)", "Focus"),
    "test-ranger": ("player2", 173222995, "Test Ranger", "Hunter"),  # (Favored Enemy's free casts: "Hunter's Mark" on Battle)
    "test-bard": ("player3", 173222716, "Test Bard", "Bardic Inspiration"),
    "test-rogue": ("player3", 173222824, "Test Rogue", ""),
    "big-c-twin": ("player4", 173220725, "Big C (twin)", "Channel Divinity"),
    "test-barbarian": ("player4", 173222366, "Test Barbarian", "Rage"),
    "test-fighter": ("player4", 173222510, "Test Fighter", "Second Wind"),
    "no-name-twin": ("player4", 173230905, "No Name (twin)", "Focus"),
    "trah-twin": ("player3", 173231727, "Trah (twin)", "Second Wind"),
}


# Each twin's real character at Brett's table (its public D&D Beyond copy, read as askdnd reads it; never driven)
REAL = {"cole-twin": 75423618, "big-c-twin": 76415207, "no-name-twin": 77663730, "trah-twin": 135831636}


def build(ddb: int) -> list[str]:
    """A character's classes, levels and subclasses from D&D Beyond's public copy: ["Druid 6 (Circle of the Moon)", …]."""
    import urllib.request

    req = urllib.request.Request(f"https://character-service.dndbeyond.com/character/v5/character/{ddb}", headers={"User-Agent": "askdnd-live-test"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)["data"]
    return sorted(f"{c['definition']['name']} {c['level']}" + (f" ({c['subclassDefinition']['name']})" if c.get("subclassDefinition") else "")
                  for c in d.get("classes") or [])


def twins_level(t: Table) -> None:
    """Each twin still matches its real character's classes and levels (Brett, Nov 5: a nightly check that says when a
    twin needs a level-up). A miss names what to change on the twin's D&D Beyond sheet."""
    for key, real in REAL.items():
        name = TWINS[key][2]
        mine, theirs = build(TWINS[key][1]), build(real)
        if not t.expect(f"{name} matches its real character", lambda: mine == theirs, 1):
            print(f"   {name} is {', '.join(mine)}; the real one is {', '.join(theirs)}: level up the twin on D&D Beyond", flush=True)


def twin(t: Table, key: str) -> None:
    """One of the twins or class sheets, as its player plays it: Battle names its classes as D&D Beyond does; its own
    resource (Rage, Second Wind, Bardic Inspiration…) spent in askdnd is spent on D&D Beyond and given back; and a
    spellcaster's slot is spent by Cast and given back by Undo."""
    seat, ddb, name, res = TWINS[key]
    sheet = t.sheet(seat, ddb=ddb)
    page = t.battle_of(seat, name)
    connects(t, page)
    before = record(sheet)
    classes = [c["definition"]["name"] for c in before.get("classes") or []]
    print("  ", name, "·", ", ".join(f"{c['definition']['name']} {c['level']}" for c in before.get("classes") or []), flush=True)
    t.expect("Battle names its classes as D&D Beyond does", lambda: all(c in page.locator("#char-sub").inner_text() for c in classes), 8)
    if res:
        button = page.locator(f'.res-go[data-use-url*="/count"]:has-text("{res}")')
        if not t.expect(f"{res} is on Battle's Resources row", lambda: button.count() > 0, 8):
            print("   resources:", page.locator('.res-go[data-use-url*="/count"]').all_inner_texts(), flush=True)
        else:
            go(page, button.first)
            page.locator('[data-use-go][data-to="use"]').first.click()
            changed(t, sheet, before, f"{res}: one is spent on D&D Beyond")
            if offered(t, page, lambda: button.first, BACK, f"{res}: askdnd's window offers it back"):
                page.locator(f"{BACK}:visible").first.click(timeout=8000)
                undone(t, sheet, before, f"{res}: given back on D&D Beyond")
                page.wait_for_timeout(1500)
            else:
                before = record(sheet)  # (the use is still spent: Cast's check below mustn't pass on it; put right after)
            page.keyboard.press("Escape")
    page.goto(page.url, wait_until="domcontentloaded")
    if page.locator(".spellbook-btn").count():  # (a spellcaster: the first spell with a slot to spend)
        spell_window(page)
        if not page.locator('select[name="way"] option').count():
            print("   no spell with a slot to spend", flush=True)
            return
        print("   spell:", page.locator(".rw-title").first.inner_text(), flush=True)
        page.locator("[data-use-go]").first.click()
        changed(t, sheet, before, "Cast: the slot is spent on D&D Beyond")
        undo_or_tidy(t, page, sheet, before, "Undo gives the slot back on D&D Beyond", seat, ddb)


def every_count(t: Table, key: str) -> None:
    """Every count on a twin's Battle (Brett, Nov 5: nothing character-specific may break at the table): each resource on
    the Resources row and each slot level or Pact Magic, Use one spent on D&D Beyond and Give one back putting it back."""
    seat, ddb, name, _ = TWINS[key]
    sheet = t.sheet(seat, ddb=ddb)
    page = t.battle_of(seat, name)
    connects(t, page)
    sel = '.res-go[data-use-url*="/count"], [data-use-url*="/count?field=slot:"], [data-use-url*="/count?field=pact:"]'
    urls = list(dict.fromkeys(page.eval_on_selector_all(sel, "els => els.filter(e => e.offsetParent).map(e => e.dataset.useUrl)")))
    print("  ", name, "·", len(urls), "counts", flush=True)
    for url in urls:
        def button():
            return page.locator(f'[data-use-url="{url}"]:visible').first
        before = record(sheet)
        go(page, button())
        what = page.locator(".rw-title:visible").first.inner_text().strip()
        use = page.locator('[data-use-go][data-to="use"]:visible').first
        if use.is_disabled():
            print(f"   {what}: none left to try", flush=True)
            page.keyboard.press("Escape")
            continue
        use.click()
        changed(t, sheet, before, f"{what}: one is spent on D&D Beyond")
        if not offered(t, page, button, BACK, f"{what}: askdnd's window offers it back"):
            continue  # (the sheet is put right after the run, and that's a miss too)
        page.locator(f"{BACK}:visible").first.click(timeout=8000)
        undone(t, sheet, before, f"{what}: given back on D&D Beyond")
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")


def party_fixes(t: Table, seat: str = "player4") -> None:
    """PR 240's three fixes on the twins (Nov 5, before a game): No Name's Darkness for a Focus Point (Shadow Arts),
    spent on D&D Beyond and given back by Undo; Big C's Lay On Hands, 3 in one press and 3 given back; and the free
    casts offered: Big C's Hellish Rebuke (Tiefling), No Name's Misty Step (Fey Touched)."""
    from urllib.parse import quote

    for key in ("no-name-twin", "big-c-twin"):
        seat, ddb, name, _ = TWINS[key]
        sheet = t.sheet(seat, ddb=ddb)
        page = t.battle_of(seat, name)
        connects(t, page)
        cid = page.url.split("/characters/")[1].split("/")[0]
        def window(path):
            return page.evaluate("u => fetch(u).then(r => r.text())", f"/characters/{cid}/{path}")
        if key == "no-name-twin":
            if (record(sheet).get("spells") or {}).get("feat"):  # (the twin's copy has Fey Touched with no spells chosen, Nov 5)
                t.expect("Misty Step offers its free cast (Fey Touched)", lambda: "Free: Fey Touched" in window("cast?key=" + quote("spell:Misty Step")), 8)
            else:
                print("   (Fey Touched has no spells chosen on this sheet: its free cast is checked on No Name's own sheet, tests/test_party_sheets.py)", flush=True)
            t.expect("Darkness offers 1 Focus Point · Shadow Arts", lambda: "1 Focus Point · Shadow Arts" in window("cast?key=" + quote("spell:Darkness")), 8)
            before = record(sheet)
            page.locator(".spellbook-btn").first.click(timeout=8000)
            go(page, page.locator('.ls-row[data-ref="spell:Darkness"] [data-use-url*="/cast?"]').first)
            ways = page.locator('select[name="way"]:visible option')
            spend = next(ways.nth(i).get_attribute("value") for i in range(ways.count()) if (ways.nth(i).get_attribute("value") or "").startswith("spend:"))
            page.locator('select[name="way"]:visible').first.select_option(spend)
            page.locator("[data-use-go]:visible").first.click(timeout=8000)
            changed(t, sheet, before, "Darkness: the Focus Point is spent on D&D Beyond")
            undo_or_tidy(t, page, sheet, before, "Undo gives the Focus Point back on D&D Beyond", seat, ddb)
        else:
            t.expect("Hellish Rebuke offers its free cast (Tiefling)", lambda: "Free: Tiefling" in window("cast?key=" + quote("spell:Hellish Rebuke")), 8)
            before = record(sheet)
            button = page.locator('.res-go[data-use-url*="/count"]:has-text("Lay On Hands"):visible').first
            go(page, button)
            page.locator('input[name="n"]:visible').first.fill("3")
            page.locator('[data-use-go][data-to="use"]:visible').first.click()
            def loh(d: dict) -> int:  # Lay On Hands' points used, on D&D Beyond's sheet
                return sum((x.get("limitedUse") or {}).get("numberUsed") or 0 for x in (d.get("actions") or {}).get("class") or [] if "Lay On Hands" in (x.get("name") or ""))
            changed(t, sheet, before, "Lay On Hands: 3 spent on D&D Beyond in one press")
            t.expect("3 at once", lambda: loh(record(sheet)) == loh(before) + 3, SLOW)
            if not offered(t, page, lambda: button, BACK, "Lay On Hands: askdnd's window offers them back"):
                continue
            page.locator('input[name="n"]:visible').first.fill("3")
            page.locator(f"{BACK}:visible").first.click(timeout=8000)
            undone(t, sheet, before, "Lay On Hands: the 3 given back on D&D Beyond")


def free_cast(t: Table, seat: str = "player4") -> None:
    """A spell's free use (Nov 10): Big C (twin)'s Hellish Rebuke (Fiendish Legacy, once a Long Rest) cast in askdnd with
    its free use spends that use on D&D Beyond, as its sheet's own Use button does; Undo gives it back."""
    from urllib.parse import quote

    sseat, ddb, name, _ = TWINS["big-c-twin"]
    sheet = t.sheet(sseat, ddb=ddb)
    tidy(t, sseat, ddb)  # (a free use left spent by an earlier try)
    page = t.battle_of(sseat, name)
    connects(t, page)
    cid = page.url.split("/characters/")[1].split("/")[0]
    window = page.evaluate("u => fetch(u).then(r => r.text())", f"/characters/{cid}/cast?key=" + quote("spell:Hellish Rebuke"))
    t.expect("Hellish Rebuke offers its free cast first", lambda: "Free: Fiendish Legacy" in window or "Free: " in window, 3)
    before = record(sheet)
    page.locator(".spellbook-btn").first.click(timeout=8000)
    go(page, page.locator('.ls-row[data-ref="spell:Hellish Rebuke"] [data-use-url*="/cast?"]').first)
    page.locator('select[name="way"]:visible').first.select_option("free")
    page.locator("[data-use-go]:visible").first.click(timeout=8000)
    changed(t, sheet, before, "Hellish Rebuke: its free use is spent on D&D Beyond")
    undo_or_tidy(t, page, sheet, before, "Undo gives the free use back on D&D Beyond", sseat, ddb)
    page.keyboard.press("Escape")


def riders(t: Table, seat: str = "player4") -> None:
    """Riders on a hit (Nov 10, PR 301), on the twins: No Name's Stunning Strike pressed on an Unarmed Strike's hit spends a
    Focus Point on D&D Beyond once Roll damage is pressed, and its Con save reaches Table rolls; Big C's Divine Smite on
    the Hammer spends a spell slot. Each is given back by its corner card's Undo."""
    for key, weapon, rider in (("no-name-twin", "Unarmed Strike", "Stunning Strike"), ("big-c-twin", "Hammer of Thunderbolts", "Divine Smite")):
        seat, ddb, name, _ = TWINS[key]
        sheet = t.sheet(seat, ddb=ddb)
        page = t.battle_of(seat, name)
        connects(t, page)
        cid = page.url.split("/characters/")[1].split("/")[0]
        page.goto(page.url.split("/characters/")[0] + f"/characters/{cid}", wait_until="domcontentloaded")  # (Sheet: every attack)
        page.evaluate("try { localStorage.setItem('askdnd.rollsAnim', 'off') } catch (e) {}")
        for _ in range(6):  # (a natural 1 offers no damage: roll again)
            page.locator(f'main [data-roll="attack"][data-label^="{weapon}"]').first.evaluate("b => b.click()")
            card = page.locator(".roll-card")
            card.wait_for(timeout=8000)
            if card.locator('[data-choice="damage"]').count():
                card.locator('[data-choice="damage"]').click()
            card.locator("[data-roll-hit]").click()
            card.locator(".rcard-result:not(.rolling)").wait_for(timeout=15000)
            if card.locator(f'[data-ride="{rider}"]').count():
                break
            page.keyboard.press("Escape")
        before = record(sheet)
        card.locator(f'[data-ride="{rider}"]').click()
        way = card.locator(f'[data-ride-way="{rider}"]')
        if way.count():  # (a slot, not a free use: askdnd can't spend a free use on D&D Beyond yet, the card says to mark it)
            labels = way.locator("option").all_inner_texts()
            print(f"   {rider}'s ways: {labels}", flush=True)
            pick = next((i for i, x in enumerate(labels) if not x.startswith("Free")), 0)
            way.select_option(index=pick)
        t.expect(f"{rider}: nothing is spent until Roll damage", lambda: not steady(changes(before, record(sheet))), 3)
        card.locator("[data-roll-dmg]").click()
        changed(t, sheet, before, f"{rider}: its cost is spent on D&D Beyond once Roll damage is pressed")
        if rider == "Stunning Strike":
            t.expect("its Con save is in Table rolls for the DM", lambda: "the target makes a Con save" in page.evaluate("fetch('/rolls?since=-1').then(r => r.text())"), 8)
        undo_or_tidy(t, page, sheet, before, f"{rider}: Undo gives it back on D&D Beyond", seat, ddb)
        page.keyboard.press("Escape")


VTT = "https://www.dndbeyond.com/games/8224496"
EXTENSION = "obpgemimnhngpcckodjkcihiahoaefpl"  # (the askdnd bridge from the Chrome Web Store, in every seat)


def open_tracker(vtt: Page) -> None:
    """The DM's VTT combat sidebar, opened by the button at the top left when it's closed."""
    if not vtt.locator("[data-testid=initiative-input]").count() or not vtt.locator("[data-testid=initiative-input]").first.is_visible():
        i = vtt.evaluate("""[...document.querySelectorAll('button')].findIndex(b => { const r = b.getBoundingClientRect(); return r.y < 60 && r.x < 120; })""")
        if i >= 0 and "Close Sidebar" not in (vtt.locator("button").nth(i).get_attribute("aria-label") or ""):
            vtt.locator("button").nth(i).click()
            vtt.wait_for_timeout(1200)


def end_combat(vtt: Page) -> None:
    """The tracker's ^ shows End Combat; a Confirm, where D&D Beyond asks one, is pressed too."""
    vtt.get_by_test_id("show-end-combat-button").click()
    vtt.get_by_role("button", name="End Combat", exact=False).last.click()
    try:
        vtt.get_by_role("button", name="Confirm").click(timeout=3000)
    except Exception:
        pass
    vtt.wait_for_timeout(2000)


def sidebar(vtt: Page) -> dict[str, float]:
    """The DM's VTT combat sidebar: each one's first name and its initiative number."""
    open_tracker(vtt)
    rows = vtt.evaluate("""[...document.querySelectorAll('[data-testid=initiative-input]')].map(e => {
        let r = e; for (let k = 0; k < 10 && r; k++) { r = r.parentElement; if (r.querySelector('img[alt]')) break; }
        const a = r && r.querySelector('img[alt]'); return [a ? a.alt.split(' ')[0] : '?', e.value]; })""")
    return {name: float(v) for name, v in rows if v not in ("", None)}


def initiative(t: Table, seat: str = "player4") -> None:
    """Initiative from askdnd (Nov 4, extension 0.12.0; Levi, VTT test with the Labs switch on): the DM's Add all
    tokens, then Levi's Initiative rolled in askdnd fills in his number in the VTT's sidebar (through the Game Log, as a
    roll from the sheet does); the DM's change in askdnd reaches the VTT through the DM's open VTT page; after Start
    Combat a roll changes nothing. The encounter is left as found (in combat or not).
    It starts as after Chrome restarts (extension 0.12.1, Nov 5): the extension's memory of askdnd cleared and the VTT
    opened before askdnd, which 0.12.0 never heard until the VTT was reloaded."""
    ctx = t.contexts["dm"]
    for page in [x for x in ctx.pages if x.url.startswith((SITE, VTT))]:
        page.close()
    for worker in [w for w in ctx.service_workers if EXTENSION in w.url]:
        worker.evaluate("chrome.storage.session.clear()")  # (where askdnd is and its key: kept only until Chrome restarts)
    vtt = t.page("dm", VTT)
    vtt.wait_for_timeout(15000)
    party = t.page("dm", f"{BETA}/party")  # (askdnd second: once it connects, the extension tells the open VTT)
    for sel in ('[aria-label="Close"]', 'button:has-text("Hide until next update")'):
        try:
            vtt.locator(sel).first.click(timeout=2000)
        except Exception:
            pass
    open_tracker(vtt)  # (End Combat is on the page while the tracker is closed, but can't be pressed)
    end = vtt.get_by_test_id("show-end-combat-button")
    fighting = end.count() > 0 and end.first.is_visible()
    if fighting:
        end_combat(vtt)
    add = vtt.get_by_role("button", name="Add all tokens")
    if add.count():  # (gone once every token is in the encounter)
        add.click()
    t.expect("the DM's VTT lists Levi waiting", lambda: "Levi" in sidebar(vtt), 20)
    party.reload()
    t.expect("askdnd hears who's waiting: Roll for Initiative", lambda: "Roll for Initiative" in " ".join(party.locator(".fight-band").all_text_contents()), 30)
    frames: list[str] = []  # (what the sheet sends and hears on its Game Log connection)
    t.sheet(seat, frames=frames)
    page = t.battle(seat)
    connects(t, page)
    sent: list[str] = []  # (what askdnd named each roll for the Game Log: "Initiative" only before Start Combat)

    def roll() -> float | None:
        """Levi's Initiative, from its own answer: the press also rolls for each familiar of his that's here, and the
        newest roll in Table rolls was sometimes the Owl's (the run read its 18 as Levi's, Nov 12)."""
        frames.clear()
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.split("?")[0].endswith("/rolls"), timeout=10000) as got:
            page.click('[data-roll="check"][data-label="Initiative"]', modifiers=["Shift"])
        j = got.value.json()
        sent.append(", ".join(str((m.get("data") or {}).get("action")) for m in (j.get("gamelog") or {}).get("messages") or []) or "(none)")
        return (j.get("roll") or {}).get("total")

    def said() -> str:
        """What each side knew at a miss: the VTT's sidebar, the name askdnd gave the roll, what the sheet sent, what the
        extension on the DM's VTT heard (its badge) and askdnd's own order (Party's rows, * on its way)."""
        on_log = [re.search(r'"action":\s*"([^"]*)"', f).group(1) for f in frames if '"action"' in f and "Initiative" in f]
        badge = vtt.evaluate("(document.getElementById('askdnd-vtt')?.shadowRoot?.textContent || '').trim()")
        party.goto(party.url, wait_until="domcontentloaded")
        rows = party.evaluate("""[...document.querySelectorAll('tr[data-ft-name]')].map(r => r.dataset.ftName.split(' ')[0] + ' '
            + ((r.querySelector('.ft-init')?.textContent || '').trim().split(/\\s/)[0]) + (r.querySelector('.ft-pending') ? '*' : '')).join(', ')""")
        band = " ".join(party.locator(".fight-band").all_text_contents()).split()[:8]
        return (f"the sidebar: {sidebar(vtt)}; askdnd named it {sent}; the sheet sent {on_log or 'nothing about Initiative'}; "
                f"the VTT's badge: {badge!r}; askdnd's order: {rows or '(none)'}; askdnd's band: {' '.join(band)!r}")
    total = float(roll())
    page.wait_for_timeout(2500)
    page.keyboard.press("Escape")
    if not t.expect(f"Levi's {total:g} fills in the VTT's sidebar", lambda: sidebar(vtt).get("Levi") == total, SLOW):
        print(f"  {said()}", flush=True)
    party.goto(party.url, wait_until="domcontentloaded")
    key = party.locator('tr[data-ft-name^="Levi"]').first.get_attribute("data-ft-key")
    party.evaluate("k => fetch('/fight/initiative', {method: 'POST', body: new URLSearchParams({key: k, to: '17.5'}), headers: {'X-Requested-With': 'fetch'}})", key)
    t.expect("the DM's change in askdnd reaches the VTT", lambda: sidebar(vtt).get("Levi") == 17.5, SLOW)
    vtt.get_by_role("button", name="Start Combat").click()

    def started() -> bool:
        party.goto(party.url, wait_until="domcontentloaded")
        return party.locator(".fight-band[data-turn]").count() > 0  # (someone's turn: no band at all isn't a fight started)
    # (the roll after it waited 2 seconds, and askdnd heard Start Combat from the DM's VTT 1 to 3 seconds after the
    # press: rolled first, it was still Initiative before Start Combat, Nov 9 to 12. A player rolls once they see it)
    t.expect("askdnd hears Start Combat", started, 30)
    sent.clear()
    roll()
    page.wait_for_timeout(8000)
    page.keyboard.press("Escape")
    if not t.expect("after Start Combat a roll changes nothing", lambda: sidebar(vtt).get("Levi") == 17.5, 1):
        print(f"  {said()}", flush=True)
    if not fighting:  # (as found)
        end_combat(vtt)


def fight_order(t: Table, seat: str = "dm") -> None:
    """Fight reports in order (issue 75; extension 0.13.0 numbers each report, askdnd drops one older than the newest):
    on the DM's VTT, two quick Next Turns, then Next Turn with End Combat right behind it. askdnd's band follows the VTT
    each time, and stays as the VTT has it (no older report lands after a newer one). The fight is left ended, as the
    nightly finds it (a fight it found running is ended too)."""
    vtt = t.page("dm", VTT)
    vtt.wait_for_timeout(8000)
    for sel in ('[aria-label="Close"]', 'button:has-text("Hide until next update")'):
        try:
            vtt.locator(sel).first.click(timeout=2000)
        except Exception:
            pass
    party = t.page("dm", f"{BETA}/party")
    open_tracker(vtt)
    end = vtt.get_by_test_id("show-end-combat-button")
    fighting = end.count() > 0 and end.first.is_visible()
    if not fighting:
        add = vtt.get_by_role("button", name="Add all tokens")
        if add.count():
            add.click()
            vtt.wait_for_timeout(2500)
        for i, box in enumerate(vtt.get_by_test_id("initiative-input").all()):  # (Start Combat needs everyone's number)
            if not box.input_value():
                box.fill(str(20 - i))
                box.press("Enter")
                vtt.wait_for_timeout(300)
        vtt.get_by_role("button", name="Start Combat").click(timeout=8000)

    def on_vtt() -> tuple[str, str]:
        """The VTT's round and whose turn (its first name)."""
        names = vtt.evaluate("[...document.querySelectorAll('[data-testid=encounter-list-item]')].map(e => ((e.querySelector('img[alt]') || {}).alt || '?').split(' ')[0])")
        turn = int(vtt.get_by_test_id("turn-text").inner_text() or 0)
        return vtt.get_by_test_id("round-text").inner_text().strip(), names[turn - 1] if 0 < turn <= len(names) else "?"

    def on_askdnd() -> tuple[str, str] | None:
        """askdnd's band on Party: its round and whose turn (first name); None with no fight."""
        party.goto(party.url, wait_until="domcontentloaded")
        return party.evaluate("""(() => { const b = document.querySelector('.fight-band[data-turn]'); if (!b) return null;
            const n = b.querySelector('.fb-who.now .fb-name'); return [(b.getAttribute('aria-label') || '').split(' ').pop(),
            n ? n.textContent.trim().split(' ')[0] : '?']; })()""")

    def same() -> bool:
        got = on_askdnd()
        return got is not None and tuple(got) == on_vtt()
    t.expect("askdnd's band shows the VTT's turn", same, 30)
    nxt = vtt.get_by_test_id("next-turn-button")
    for _ in range(3):
        nxt.click()
        nxt.click()  # (a quick double Next Turn: two reports at once)
        t.expect(f"after two quick Next Turns, askdnd shows {on_vtt()[1]}'s turn as the VTT does", same, 30)
        vtt.wait_for_timeout(8000)
        if not t.expect("and still does 8 seconds later", same, 1):
            print(f"   the VTT: {on_vtt()}; askdnd: {on_askdnd()}", flush=True)
    nxt.click()
    end_combat(vtt)  # (End Combat right behind a turn)
    t.expect("End Combat right after a turn ends askdnd's fight", lambda: on_askdnd() is None, 30)
    vtt.wait_for_timeout(8000)
    t.expect("and it stays ended", lambda: on_askdnd() is None, 1)


RUNS = {"free-cast": free_cast, "closed-sheet": closed_sheet, "game-log": game_log, "close-after-roll": close_after_roll, "hit-points": hit_points, "condition": condition,
        "cast": cast, "resource": resource, "coins": coins, "rests": rests, "temp-hp": temp_hp, "death-saves": death_saves,
        "inspiration": inspiration, "exhaustion": exhaustion, "inventory": inventory, "prepare": prepare, "give": give, "remove-used": remove_used,
        "loot": loot, "add-item": add_item, "dm-backup": dm_backup, "wild-shape": wild_shape,
        "pact-cast": pact_cast, "cross-cast": cross_cast, "short-rest": short_rest, "in-form": in_form, "creature-hp": creature_hp,
        "familiar": familiar, "initiative": initiative, "unreachable": unreachable,
        "wild-companion": wild_companion, "wild-shape-forms": wild_shape_forms, "learn-spells": learn_spells,
        "heal-apply": heal_apply}


def _twin_run(key: str):
    def run(t: Table, seat: str = TWINS[key][0]) -> None:  # (its seat, for the setup check and tidying)
        twin(t, key)
    run.__doc__ = f"{TWINS[key][2]}: " + (twin.__doc__ or "")
    return run


RUNS |= {key: _twin_run(key) for key in TWINS} | {"twins-level": twins_level}
# The party's twins, deeper (Nov 5, the night before a game): every count on Battle, and Cole's Wild Shape (Moon forms)
PARTY_TWINS = ("cole-twin", "big-c-twin", "no-name-twin", "trah-twin")


def _every_run(key: str):
    def run(t: Table, seat: str = TWINS[key][0]) -> None:
        every_count(t, key)
    run.__doc__ = f"{TWINS[key][2]}: " + (every_count.__doc__ or "")
    return run


TWIN_OF = {f"{k}-every": k for k in PARTY_TWINS} | {"cole-twin-wild-shape": "cole-twin"}  # (each run's twin, for tidying)
RUNS["party-fixes"] = party_fixes
RUNS["riders"] = riders
RUNS["aid"] = aid  # (Roadmap item 19, extension 0.14.0)
RUNS["give-homebrew"] = give_homebrew
RUNS["mastery"] = mastery
RUNS["spellbook-copy"] = spellbook_copy  # (Roadmap item 19 step 206)
RUNS["fight-order"] = fight_order  # (issue 75)
RUNS |= {f"{k}-every": _every_run(k) for k in PARTY_TWINS}
RUNS["cole-twin-wild-shape"] = lambda t, seat="player2": wild_shape(t, seat, "cole-twin")
# Runs about the player's own open sheet itself (its pill, its Game Log, the DM stepping in when it closes): --via-dm leaves them out
SHEET_ONLY = {"closed-sheet", "game-log", "close-after-roll", "dm-backup", "initiative", "unreachable", "fight-order"}  # (unreachable closes every way in; initiative: a roll reaches the VTT through the sheet's own Game Log)
# What a run may leave changed on a sheet: D&D Beyond's own bookkeeping, and the inventory run's stock once it's there
# Runs left out of part 1 (and the nightly) until the seats have what they need: named, they run
WAITING: set[str] = set()
KEPT = ("dateModified", "providedFrom", "readonlyUrl", "definition", "inventory", "campaign", "decorations")


def stocked(data: dict) -> dict:
    """The items the runs use, as they stand on a sheet: how many, how many charges spent, equipped and attuned."""
    rows = {name: [i for i in data.get("inventory") or [] if i["definition"]["name"] == name] for name in (*STOCK, "Crossbow Bolts")}
    return {name: {"quantity": sum(i["quantity"] for i in its), "used": sum((i.get("limitedUse") or {}).get("numberUsed") or 0 for i in its),
                   "equipped": any(i.get("equipped") for i in its), "attuned": any(i.get("isAttuned") for i in its)} for name, its in rows.items() if its}


def as_found(t: Table, before: dict) -> None:
    """Each test sheet is back as part 1 found it: what a run changes, it puts back (a miss here is a run that didn't).
    The inventory is left out (D&D Beyond rebuilds its rows), but the items the runs use are compared (issue 483)."""
    def items(seat: str, was: dict, now: dict) -> list:
        """What's different, but for what's as it should be: an item a run stocked (`stock`: player2 only, issue 499), and a charge a Long Rest gave back."""
        filled = lambda k: seat == "player2" and k in STOCK and now.get(k, {}).get("quantity") == STOCK[k][2]
        fine = {k: v | {"used": min(v["used"], now.get(k, v)["used"])} | ({"quantity": max(v["quantity"], STOCK[k][2])} if filled(k) else {}) for k, v in was.items()}
        return changes(fine, {k: v for k, v in now.items() if k in was or not filled(k)}, ".items")

    for seat, was in before.items():
        sheet = t.sheet(seat)
        def left(sheet=sheet, was=was) -> list:
            now = record(sheet)
            return steady(changes({k: v for k, v in was.items() if k not in KEPT}, {k: v for k, v in now.items() if k not in KEPT})) + items(seat, stocked(was), stocked(now))
        if not t.back(f"{seat}'s sheet is back as found", lambda: not left(), 30):  # (D&D Beyond can serve an older copy for a moment)
            print("  still changed:", show(left()), flush=True)


# How many runs missing at once still get an issue each: more than this, and something bigger broke (the seats, askdnd,
# D&D Beyond), said once
MANY = 8  # more runs than this missing in one night (part 1 and through the DM together) is one issue, not one each
# A run that passed only on a second try on this many of the last nights it ran (this one too) is filed once (issue 163)
REPEATS = (3, 7)
TRY_ALERT = "try-alert"  # (the run a deliberate miss is noted under: real_table_nightly.sh --try-alert)
STOPPED = "stopped"  # (the run a part stopped over its time is noted under)

Send = tuple[list[str], str, str, list[str]]  # (Sentry fingerprint, level, title, what it was about)


def run_of(what: str) -> str:
    """The run a result belongs to ("trah-twin-every: …", its second try's too); a result before any run (the seats,
    setup, clean sheets) is "start"."""
    return what.split(": ", 1)[0].removesuffix(" (again)") if ": " in what else "start"


def second_tries(line: dict) -> set[str]:
    """The runs of one night's line in logs/results.jsonl that passed only on a second try: tried again (their checks
    named "… (again)") and passed every check then. Read from the checks themselves, so older lines count too."""
    again: dict[str, bool] = {}
    for c in line.get("checks") or []:
        if str(c.get("run") or "").endswith(" (again)"):
            run = c["run"].removesuffix(" (again)")
            again[run] = again.get(run, True) and bool(c.get("ok"))
    return {run for run, ok in again.items() if ok}


def missed_runs(line: dict) -> set[str]:
    """The runs of one line in logs/results.jsonl that missed: a check that failed, and no second try that passed."""
    return {run_of(f"{c['run']}: {c.get('what')}" if c.get("run") else str(c.get("what")))
            for c in line.get("checks") or [] if c.get("ok") is False} - second_tries(line)


def by_night(lines: list[dict], run: str, line: dict) -> list[tuple[str, list[dict]]]:
    """The nights of `line`'s kind (after a deploy, part 1, or through the DM) on which `run` ran, oldest first, each
    with its lines (a day with a run by hand as well counts once); tonight, `line`'s, last."""
    def same(x: dict) -> bool:
        return bool(x.get("after_deploy")) == bool(line.get("after_deploy")) and (
            bool(line.get("after_deploy")) or bool(x.get("via_dm")) == bool(line.get("via_dm")))

    def ran(x: dict) -> bool:  # (setup, start and after aren't runs: every line has them)
        return run not in RUNS or run in (x.get("runs") or []) or run in missed_runs(x) | second_tries(x)

    nights: dict[str, list[dict]] = {}
    for x in [*lines, line]:
        if x.get("at") and same(x) and (ran(x) or x is line):
            nights.setdefault(x["at"][:10], []).append(x)
    return sorted(nights.items())


def missing_since(lines: list[dict], run: str, line: dict) -> str:
    """The first of the nights in a row, up to tonight, that `run` has missed (the nights it didn't run don't break
    them): its Sentry issue's date, so a run missing night after night is one issue, and one that passed and then
    misses again is a new one, which Workshop Vibes is sent (it sends only issues first seen in the last 2 days)."""
    nights = by_night(lines, run, line)
    since = nights[-1][0]
    for day, xs in reversed(nights[:-1]):
        if not any(run in missed_runs(x) for x in xs):
            break
        since = day
    return since


def repeating(lines: list[dict], run: str, line: dict) -> tuple[int, str, bool]:
    """For a run that passed only on a second try tonight: on how many of the last REPEATS[1] nights it ran it did so
    (tonight's too), since when it has (the first of those nights with no REPEATS[1] nights in a row free of it since:
    its Sentry issue's date), and whether that was already sent from a night since then (a line's "sent", written only
    when the run reported to Sentry: a run by hand without --sentry never uses it up)."""
    nights = by_night(lines, run, line)
    flaky = [any(run in second_tries(x) for x in xs) for _, xs in nights]
    count = sum(flaky[-REPEATS[1]:])
    start, free = len(nights) - 1, 0
    for i in range(len(nights) - 2, -1, -1):
        free = 0 if flaky[i] else free + 1
        if free >= REPEATS[1]:
            break
        if flaky[i]:
            start = i
    since = nights[start][0]
    key = fingerprint_key(line)
    sent = any(["live-test", key, run, "second-try", since] in (x.get("sent") or [])
               for _, xs in nights[start:-1] for x in xs)
    return count, since, sent


def missed_that_night(lines: list[dict], day: str, after_deploy: bool) -> int:
    """How many runs missed on `day`: part 1 and through the DM together (a run missing in both counts twice), or the
    most of one deploy's check. Only lines that reported (a run by hand without --sentry sent nothing)."""
    xs = [x for x in lines if (x.get("at") or "")[:10] == day and bool(x.get("after_deploy")) == after_deploy and x.get("reported")]
    counts = [len(missed_runs(x)) for x in xs]
    return (max(counts, default=0)) if after_deploy else sum(counts)


def many_since(lines: list[dict], line: dict) -> str:
    """The first of the nights in a row, up to tonight, with more than MANY runs missing: the "many" issue's date, so a
    run of broken nights is one issue, and a broken night after a good one a new one."""
    after = bool(line.get("after_deploy"))
    days = sorted({(x.get("at") or "")[:10] for x in lines if x.get("at") and bool(x.get("after_deploy")) == after})
    since = (line.get("at") or "")[:10]
    for day in reversed([d for d in days if d < since]):
        if missed_that_night(lines, day, after) <= MANY:
            break
        since = day
    return since


def fingerprint_key(line: dict) -> str:
    return "after-deploy" if line.get("after_deploy") else "part-1-via-dm" if line.get("via_dm") else "part-1"


def to_send(lines: list[dict], line: dict, missed: list[str]) -> list[Send]:
    """What tonight's `line` sends to Sentry, given the lines before it in logs/results.jsonl and tonight's misses
    (each "run: what"). Each fingerprint holds a date, because Sentry groups by fingerprint and app/fft/sentry_in.py
    sends Workshop Vibes only an issue first seen in the last 2 days (review of PR 638, Dec 8: a fingerprint without a
    date is an issue first seen long ago, and never reaches Workshop Vibes again):
    - a run that missed twice: an error in an issue of its own, dated the first night of its misses in a row
      (`missing_since`), sent every night it misses (Dec 8: every miss of part 1 since Nov 2 joined ASKDND-V2-D); one
      that missed with no second try (the part was out of time, or --once) is a warning there;
    - more than MANY runs missing in one night (counting what part 1 already sent tonight, for through the DM): one
      error, in an issue of that night's, the same one for both parts;
    - a run that passed only on a second try: sent once, as a warning, on the night it reaches REPEATS[0] of its last
      REPEATS[1] nights, in an issue dated when it started (`repeating`); not every night (issue 296: 61 events in a
      month);
    - --try-alert's deliberate miss: an issue of its own each time, dated to the second, so each try reaches Workshop
      Vibes.
    After a deploy (`after_deploy`) counts its own: its misses in a row by day, at most MANY a deploy, and no repeats."""
    key = fingerprint_key(line)
    today = (line.get("at") or "")[:10]
    part = f"Live test after deploying {line['after_deploy']}" if line.get("after_deploy") else \
        f"Live test part 1{' through the DM' if line.get('via_dm') else ''}"
    runs: dict[str, list[str]] = {}
    for what in missed:
        runs.setdefault(run_of(what), []).append(what)
    sends: list[Send] = [(["live-test", key, TRY_ALERT, line.get("at") or ""], "error",
                          f"{part}: a deliberate miss, to try the alert ({line.get('at')})", runs.pop(TRY_ALERT))] if TRY_ALERT in runs else []
    # the runs part 1 (or through the DM) already missed tonight count toward MANY: a night broken for both is one issue
    # each, not 16
    earlier = 0 if line.get("after_deploy") else missed_that_night(lines, today, False)
    if runs and len(runs) + earlier > MANY:
        first = next(iter(runs.values()))[0]
        sends.append((["live-test", "after-deploy" if line.get("after_deploy") else "nightly", "many", many_since(lines, line)],  # (both parts': issue 363)
                      "error", f"{part}: {len(runs)} runs missed ({first[:120]})", [w for ws in runs.values() for w in ws]))
    else:
        once = set(line.get("tried_once") or [])  # (no second try, for time or --once: a warning, not a miss twice over; issue 363)
        sends += [(["live-test", key, run, missing_since(lines, run, line)], "warning" if run in once else "error",
                   f"{part}: {run} missed{', not tried again' if run in once else ''} ({whats[0][:120]})", whats)
                  for run, whats in runs.items()]
    if not line.get("after_deploy"):
        for run in sorted(second_tries(line)):
            n, since, sent = repeating(lines, run, line)
            if n >= REPEATS[0] and not sent:
                sends.append((["live-test", key, run, "second-try", since], "warning",
                              f"{part}: {run} passed only on a second try on {n} of the last {REPEATS[1]} nights", [run]))
    return sends


def past() -> list[dict]:
    """Every line in logs/results.jsonl (`history`), oldest first; none when there's no file yet, and a line that
    can't be read (cut short as the Mini lost power) is left out, not the whole file."""
    out = []
    try:
        with open("logs/results.jsonl") as f:
            for x in f:
                try:
                    line = json.loads(x)
                except ValueError:
                    continue
                if isinstance(line, dict):
                    out.append(line)
    except OSError:
        pass
    return out


TAKES = 10  # seconds Sentry has to answer one report


def report(sends: list[Send], ran: list[str], log: str) -> list[list[str]]:
    """To Sentry (askdnd-v2), where the app's own errors go and alert Brett, and from there to Workshop Vibes (askdnd
    sends each new Sentry issue on as a note, app/fft/sentry_in.py). What's sent, and in which issue: `to_send`.
    Returns the fingerprints Sentry took, so the history says only what went: one that didn't is sent again on a later
    night. Each is sent before the next and counts once Sentry answered: an event id only says it was queued, and sending
    it can still fail without a word (issue 363)."""
    import os

    import sentry_sdk
    from sentry_sdk.transport import HttpTransport

    went: list[list[str]] = []
    lost: list[str] = []

    class Heard(HttpTransport):
        def on_dropped_event(self, reason):  # (Sentry out of reach, or it answered no)
            lost.append(str(reason))

    try:
        sentry_sdk.init(dsn=os.environ["SENTRY_DSN"], environment="live-test", server_name="mac-mini", default_integrations=False,
                        transport=Heard)
        for fingerprint, level, title, whats in sends:
            with sentry_sdk.new_scope() as scope:
                scope.fingerprint = fingerprint
                scope.set_tag("source", "live-test")
                scope.set_context("live test", {"runs": ", ".join(ran), "what": list(whats)[:40], "log": log[-6000:]})
                lost.clear()
                if sentry_sdk.capture_message(title, level=level):
                    asked = time.monotonic()
                    sentry_sdk.flush(TAKES)  # (its callback comes after 0.1 s, long before it gives up: the clock says it did)
                    if time.monotonic() - asked >= TAKES:
                        lost.append("no answer in time")
                    if lost:
                        print("Sentry didn't take it:", title[:120], lost[0], flush=True)
                    else:
                        went.append(fingerprint)
    except Exception as e:  # (no key, or Sentry out of reach: the night's line is still written)
        print("Sentry didn't take it:", type(e).__name__, str(e)[:200], flush=True)
    return went


class Kept:
    """What a run prints, kept for the report as well as shown."""

    def __init__(self, out):
        self.out, self.text = out, []

    def write(self, text: str) -> int:
        self.text.append(text)
        return self.out.write(text)

    def flush(self) -> None:
        self.out.flush()


# Each test sheet between runs: nothing taken, marked or spent. A run leaves it so, since it puts back what it changes.
TIDYING = """async ([id, ops]) => {
  const t = await fetch('https://auth-service.dndbeyond.com/v1/cobalt-token', {method: 'POST', credentials: 'include'});
  const h = {'Content-Type': 'application/json', Authorization: 'Bearer ' + (await t.json()).token};
  const out = [];
  for (const [method, path, body] of ops)
    out.push((await fetch('https://character-service.dndbeyond.com/character/v5/' + path, {method, headers: h, body: JSON.stringify({characterId: id, ...body})})).status);
  return out;
}"""


def left_over(d: dict) -> list[str]:
    ds = d.get("deathSaves") or {}
    return ([f"{d['removedHitPoints']} Hit Points down"] if d.get("removedHitPoints") else []) + (
        [f"{d['temporaryHitPoints']} Temporary Hit Points"] if d.get("temporaryHitPoints") else []) + (
        ["death save marks"] if ds.get("successCount") or ds.get("failCount") else []) + (
        [f"conditions {[c['id'] for c in d['conditions']]}"] if d.get("conditions") else []) + (
        ["Hit Point Dice spent"] if any(c.get("hitDiceUsed") for c in d["classes"]) else []) + (
        ["spell slots spent"] if any(x.get("used") for x in d.get("spellSlots") or []) else []) + (
        ["Pact slots spent"] if any(x.get("used") for x in d.get("pactMagic") or []) else []) + (
        ["limited uses spent"] if spent(d) else [])


def tidy(t: Table, seat: str, ddb: int | None = None) -> list[str]:
    """What's left over on a seat's sheet, put right on D&D Beyond as the seat's player could on the sheet: hit points,
    death saves, conditions, and (Nov 5: a night's misses spent Levi's Pact slots and Wild Shape uses, and the next
    night's runs failed on them) slots and limited uses. Returns what was left over."""
    sheet = t.sheet(seat, ddb=ddb)
    d = record(sheet)
    found = left_over(d)
    ops = ([["PUT", "life/hp/damage-taken", {"removedHitPoints": 0, "temporaryHitPoints": 0}]] if d.get("removedHitPoints") or d.get("temporaryHitPoints") else []) + (
        [["PUT", "life/death-saves", {"failCount": 0, "successCount": 0}]] if (d.get("deathSaves") or {}).get("failCount") or (d.get("deathSaves") or {}).get("successCount") else []) + [
        ["DELETE", "condition", {"id": c["id"]}] for c in d.get("conditions") or []] + [
        ["PUT", "spell/slots", {f"level{x['level']}": 0}] for x in d.get("spellSlots") or [] if x.get("used")] + [
        ["PUT", "spell/pact-magic", {f"level{x['level']}": 0}] for x in d.get("pactMagic") or [] if x.get("used")] + [
        ["PUT", "action/limited-use", {"id": str(x["id"]), "entityTypeId": str(x.get("entityTypeId")), "uses": 0}]
        for g in d["actions"].values() for x in g or [] if (x.get("limitedUse") or {}).get("numberUsed")] + [
        ["PUT", "action/limited-use", {"id": str(x["id"]), "entityTypeId": str(x.get("entityTypeId")), "uses": 0}]  # (a spell's free use)
        for g in (d.get("spells") or {}).values() for x in g or [] if (x.get("limitedUse") or {}).get("maxUses") and (x.get("limitedUse") or {}).get("numberUsed")]
    if ops:
        print("  put right on D&D Beyond:", "; ".join(found), sheet.evaluate(TIDYING, [ddb or SHEETS[seat], ops]), flush=True)
    return found


def clean_start(t: Table, seat: str) -> None:
    """Part 1 starts on clean sheets. Anything left over (a run before this one that didn't put it back) is a miss, and
    is put right so the runs can start."""
    found = tidy(t, seat)
    t.note(not found, f"{seat}'s sheet starts clean")
    print("PASS" if not found else "FAIL", f"{seat}'s sheet starts clean", "; ".join(found), flush=True)


def seated(t: Table, seats: set[str]) -> tuple[set[str], dict[str, str]]:
    """Setup, before any run (Nov 3: player2's seat had been changed to play another character, and every run on it
    missed): each player's seat plays its test sheet on beta, and every seat has the same extension. A seat that isn't
    set up is a setup miss, said once, and the runs on it are left out instead of each missing for the same reason.
    Returns (the seats that are set up, each seat's extension version)."""
    ready, versions = set(), {}
    for seat in sorted(seats):
        try:
            page = t.battle(seat)
            href = page.get_attribute(".char-name .sheet-open", "href", timeout=10000) or ""
            page.wait_for_function("document.body.dataset.bridgeVersion", timeout=10000)
            versions[seat] = page.evaluate("document.body.dataset.bridgeVersion")
        except Exception as e:
            t.note(False, f"setup: {seat}'s seat opens its character on beta ({type(e).__name__})")
            continue
        if str(SHEETS[seat]) not in href:
            t.note(False, f"setup: {seat}'s seat plays its test sheet {SHEETS[seat]} (it plays {href.rsplit('/', 1)[-1] or 'none'})")
            continue
        ready.add(seat)
    try:  # (the DM's seat makes changes too: through the DM, the loot and the VTT)
        page = t.page("dm", f"{BETA}/party")
        page.wait_for_function("document.body.dataset.bridgeVersion", timeout=10000)
        versions["dm"] = page.evaluate("document.body.dataset.bridgeVersion")
    except Exception as e:
        t.note(False, f"setup: the DM's seat has the extension ({type(e).__name__})")
    if len(set(versions.values())) > 1:
        t.note(False, f"setup: every seat has the same extension ({', '.join(f'{k} {v}' for k, v in sorted(versions.items()))})")
    print("  seats ready:", ", ".join(sorted(ready)) or "none", "· extension", ", ".join(sorted(set(versions.values()))) or "unknown", flush=True)
    return ready, versions


def attempt(t: Table, name: str) -> list[str]:
    """One run, then its sheets tidied: a run that left something behind misses here, and the next run starts clean
    whatever this one did (Nov 5: one run's leftovers made four more miss), every sheet it opened, a twin's too (Dec 8:
    riders and party-fixes spend on the twins, and their leftovers were blamed on the twins' own runs). Returns its misses."""
    start, t.opened = len(t.results), set()
    t.until, t.offer_misses = time.time() + RUN_BUDGET, 0
    try:
        RUNS[name](t)
    except Exception as e:  # one run going wrong is a result, and the rest still run
        lines = str(e).splitlines()
        at = next((x.strip() for x in lines if "waiting for" in x), "")  # (what it was waiting for)
        t.note(False, f"stopped with {type(e).__name__}: {lines[0][:120] if lines else ''} {at[:160]}")
        print("FAIL", t.results[-1][1], flush=True)
        try:
            shot = f"logs/stopped-{time.strftime('%Y-%m-%d-%H%M')}-{name}.png"
            t.last.screenshot(path=shot)
            print("  what it was looking at:", shot, flush=True)
        except Exception:
            pass
    t.until = float("inf")
    twin = TWINS.get(name) or TWINS.get(TWIN_OF.get(name, ""))
    others = sorted(t.opened | ({(twin[0], twin[1])} if twin else set()))
    called = {ddb: who for _, ddb, who, _ in TWINS.values()}
    for seat, ddb in [(s, None) for s in sorted(used([name]))] + others:
        try:
            left = tidy(t, seat, ddb)
        except Exception as e:
            left = [f"couldn't be read ({type(e).__name__})"]
        if left:
            t.note(False, f"put back {called.get(ddb, ddb) if ddb else seat}'s sheet ({'; '.join(left)})")
    return [what for ok, what in t.results[start:] if ok is False]


def history(t: Table, names: list[str], versions: dict, via_dm: bool, deployed: str = "") -> dict:
    """The night's results, one line in logs/results.jsonl on the Mini (scripts/live_results.py reads them): which
    checks pass every night, which only sometimes, and which are getting slower. Returned, not yet written (`write`):
    what it sends to Sentry is decided from the lines before it, and kept in it."""
    from datetime import datetime

    return {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "via_dm": via_dm, "after_deploy": deployed or None,
            "runs": names, "extension": versions, "checks": t.checks, "tried_once": t.tried_once}


def write(line: dict) -> None:
    import os

    os.makedirs("logs", exist_ok=True)
    with open("logs/results.jsonl", "a") as f:
        f.write(json.dumps(line) + "\n")


def run_part(t: Table, names: list[str], once: bool = False) -> None:
    """Each run of a part in turn, a run that missed tried once more, until PART_BUDGET is spent."""
    until = time.time() + PART_BUDGET
    for i, name in enumerate(names):
        if time.time() > until:  # (a night where much is broken: GitHub's timer comes first)
            t.run = STOPPED  # (the part's own miss, not the last run's)
            t.note(False, f"over {PART_BUDGET // 60} minutes, {len(names) - i} runs not tried ({', '.join(names[i:])[:200]})")
            print("FAIL", t.results[-1][1], flush=True)
            break
        hold_seats()
        print("==", name, flush=True)
        t.run = name
        first = attempt(t, name)
        if first and (once or time.time() >= until):
            t.tried_once.append(name)
        elif first:
            # A second try, on tidied sheets: missed twice is askdnd's (or D&D Beyond changed); passed the second
            # time, the first try's misses are kept as passed only on a second try, which is still worth knowing
            # (timing bugs so far only showed in some runs), but isn't an alarm
            print("  missed: trying it once more", flush=True)
            t.run = f"{name} (again)"
            if not attempt(t, name):
                t.results = [(None if ok is False and what.startswith(f"{name}: ") else ok, what) for ok, what in t.results]


def used(names: list[str]) -> set[str]:
    """The sheets these runs act on (each run names its seats as defaults)."""
    import inspect

    return {p.default for n in names for p in inspect.signature(RUNS[n]).parameters.values() if p.default in SHEETS}


def main() -> int:
    args = sys.argv[1:]
    to_sentry = "--sentry" in args
    via_dm = "--via-dm" in args
    deployed = next((a.split("=", 1)[1] for a in args if a.startswith("--after-deploy=")), "")  # (real_table_after_deploy.sh)
    names = [a for a in args if not a.startswith("--")] or [n for n in RUNS if n not in WAITING and (not via_dm or n not in SHEET_ONLY)]
    if via_dm and set(names) & SHEET_ONLY:
        print("Not through the DM (they're about the player's own sheet):", ", ".join(sorted(set(names) & SHEET_ONLY)))
        names = [n for n in names if n not in SHEET_ONLY]
    sys.stdout = out = Kept(sys.stdout)
    with sync_playwright() as p:
        t = Table(p, via_dm=via_dm)
        if via_dm:
            print("== through the DM: every sheet closed, the DM's seat on the campaign page", flush=True)
        if "--try-alert" in args:  # (a deliberate miss: checks the way to Sentry, real_table_nightly.sh --try-alert)
            t.run = TRY_ALERT
            t.note(False, "a deliberate miss, to try the alert (--try-alert)")
            t.run = ""
        versions: dict = {}
        opened = True
        try:
            ready, versions = seated(t, used(names)) if used(names) else (set(), {})
            names = [n for n in names if used([n]) <= ready]  # (a run on no seat, twins-level, always runs)
            if "inventory" in names:
                stock(t.sheet("player2"))  # (before the sheets are noted: stocking is setting up, not a run's change)
            for seat in sorted(used(names)):
                clean_start(t, seat)
            before = {seat: record(t.sheet(seat)) for seat in SHEETS if seat in used(names)}
            t.found = before
        except Exception as e:  # (the seats aren't open, or D&D Beyond can't be reached)
            t.note(False, f"the seats open: {type(e).__name__}: {str(e)[:200]}")
            print("FAIL", t.results[-1][1], flush=True)  # (in the log too: issue 324 was only in Sentry)
            before, opened = {}, False
        run_part(t, names if opened else [], once="--once" in args)
        if before:
            t.run = "after"
            as_found(t, before)
        line = history(t, names, versions, via_dm, deployed)
    missed = [what for ok, what in t.results if ok is False]
    flaky = [what for ok, what in t.results if ok is None]
    print(f"{sum(1 for ok, _ in t.results if ok)} of {len(t.results)} as expected", flush=True)
    if flaky:
        print("Passed only on a second try:", *flaky, sep="\n  ", flush=True)
    sends = to_send(past(), line, missed)
    repeats = [title for f, _, title, _ in sends if "second-try" in f]
    if repeats:
        print("Passed only on a second try, again and again (filed):", *repeats, sep="\n  ", flush=True)
    # "reported" and "sent": a run by hand without --sentry sent nothing, so it never counts as having filed a repeat,
    # and "sent" holds only what Sentry took
    went: list[list[str]] = []
    try:
        if sends and to_sentry:
            went = report(sends, names, "".join(out.text))
    finally:
        write({**line, "reported": to_sentry, "sent": went})
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
