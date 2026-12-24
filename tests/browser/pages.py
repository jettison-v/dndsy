"""Driving askdnd's pages by what things are, not where they sit or what they say (Nov 13, the test foundations), so
a change to the menu bar's layout or wording touches the page, not every test. The page marks them for this: each
menu is a door (`[data-door="account" | "manage" | "admin" | "help" | "more" | "party" | "campaign"]`, opened by the
button whose `data-menu` names its id), each item in it `[data-item="<key>"]`, and the Live pill its state in
`data-tone` (step, via, bad, warn, none). tests/menu.py reads the same marks from a page's HTML.

    click_item(page, "tour")       opens whichever door holds that item, then presses it
    open_door(page, "account")     opens a door's menu; returns its locator
    tone(page)                     the Live pill's tone now
    wait_tone(page, "step")        until the pill says so (or one of several)
"""

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

# The door that holds an item, opened by its own button (the one on screen: a phone's bottom bar has its own)
_OPEN = """item => {
  const el = document.querySelector('[data-item="' + item + '"]');
  const menu = el && el.closest('[data-door]');
  if (!menu) return 'no such item: ' + item;
  if (!menu.hidden) return '';
  const btn = [...document.querySelectorAll('[data-menu="' + menu.id + '"]')].find(b => b.checkVisibility());
  if (!btn) return 'no button on screen opens ' + menu.id;
  btn.click();
  return '';
}"""


def open_door(page: Page, key: str) -> Locator:
    """Open a door's menu (if it isn't open) and return it."""
    menu = page.locator(f'[data-door="{key}"]').first
    if menu.is_hidden():
        menu_id = menu.get_attribute("id")
        page.locator(f'[data-menu="{menu_id}"]:visible').first.click()
        menu.wait_for(state="visible")
    return menu


def click_item(page: Page, item: str) -> None:
    """Press an item of the menu bar's menus wherever it lives now: its door is opened first."""
    problem = page.evaluate(_OPEN, item)
    assert not problem, problem
    page.locator(f'[data-item="{item}"]:visible').first.click()


def tone(page: Page) -> str:
    return page.locator("#live-pill").get_attribute("data-tone") or ""


def wait_tone(page: Page, *tones: str, timeout: float = 10000) -> None:
    """Until the Live pill's tone is one of these."""
    try:
        page.wait_for_function("ts => ts.includes(document.getElementById('live-pill')?.dataset.tone)", arg=list(tones), timeout=timeout)
    except PlaywrightTimeout as e:
        said = page.evaluate("""() => { const p = document.getElementById('live-pill');
            return `${p ? p.dataset.tone + ' (' + p.innerText.trim() + ')' : 'no pill'}, live connection ${window.askdndLive && window.askdndLive.up ? 'up' : 'down'}, `
                 + `extension ${document.body.dataset.bridgeVersion || 'not heard'}` }""")
        raise PlaywrightTimeout(f"the Live pill never said {' or '.join(tones)}: {said}") from e


def press(locator: Locator) -> None:
    """Press a button whose form redraws the page in place (app.js "A press redraws in place") and wait until askdnd has
    answered and the page is redrawn: its marker, `data-pressing` on <html>, is gone. Never wait on the address: it may
    not change (Nov 19, a Feedback test read the database before the reply was saved)."""
    locator.click()
    locator.page.wait_for_function("() => !document.documentElement.dataset.pressing")


def search(page: Page, words: str) -> None:
    """Search (⌘K or Ctrl+K) for these words and press Enter on the best match, once the list is drawn for them. Enter
    acts on the list shown, which waits for the page's search index: a fixed pause before it left Enter on a list still
    loading, where nothing happens (issue 289, the index read again as a sheet connected). The list says which words
    it was drawn for (`data-q`)."""
    page.keyboard.press("ControlOrMeta+k")  # (Ctrl+K on Linux, where GitHub runs it)
    page.locator("#search-q").fill(words)
    drawn = words.strip().lower().replace('"', '\\"')
    page.locator(f'#search-list[data-q="{drawn}"] .search-res.on').wait_for()
    page.locator("#search-q").press("Enter")


def box_now(page: Page, css: str) -> dict:
    """The box of the first element matching `css` that's on screen, found and measured in one step inside the page
    (waiting until there is one). A locator's bounding_box finds it and measures it in two, and a page that shows a new
    copy of itself in between gave None (issue 288: the table's map, drawn again after Place the party). Returns the box
    itself because tests/browser/conftest.py's wait_for_function returns the value, not Playwright's handle."""
    return page.wait_for_function("""css => { const el = [...document.querySelectorAll(css)].find(e => e.checkVisibility());
      const r = el && el.getBoundingClientRect();
      return r && r.width && r.height ? { x: r.x, y: r.y, width: r.width, height: r.height } : null; }""", arg=css)


def click_now(page: Page, css: str, nth: int = 0) -> None:
    """Click the nth button matching `css` as the page has it now: found and clicked in one step inside the page.
    A locator's evaluate finds the element and runs its script in two, so a list that redraws itself in between (Table
    rolls polls and hears live updates) left the click on a copy no longer on the page, where nothing happens (issue 113).
    Fails if there's no such button."""
    said = page.evaluate("""([css, nth]) => { const b = document.querySelectorAll(css)[nth];
      if (!b) return 'nothing matches ' + css; b.click(); return ''; }""", [css, nth])
    if said:
        raise AssertionError(said)
