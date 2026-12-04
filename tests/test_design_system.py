"""The design system's guardrail (roadmap step 9, Brett 2026-10-22): the stylesheet uses the tokens in
app.css's :root for text sizes, colors and screen widths, so the app doesn't drift again.

Every text size, color and screen width outside :root fails the test. When something truly needs a new
value, add a token to :root (and DESIGN.md › Visual system) on purpose. Sizes in em are allowed: they
scale a parent that already uses a token.
"""

import re
from pathlib import Path

CSS = (Path(__file__).parent.parent / "app" / "static" / "app.css").read_text()
TEMPLATES = Path(__file__).parent.parent / "app" / "templates"
SCREEN_WIDTHS = {640, 641, 900, 901, 999, 1000, 1099, 1100, 1200, 1240, 1241, 1360}  # phone, tablet, wide (and the pixel either side); the menu bar's
# collapse order (docs/DESIGN.md › Navigation: 1360 the word askdnd, 1200 your character's name, 1100 the Live pill's short words, 1000 the campaign's name)



def _without_tokens(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return re.sub(r":root\s*\{[^}]*\}", "", css)  # the token blocks are where values belong


def offenders() -> dict[str, list[str]]:
    css = _without_tokens(CSS)
    sizes = [v.strip() for v in re.findall(r"font-size:\s*([^;}]+)", css)
             if not re.match(r"(var\(--fs-|inherit|calc\(var\(--fs-|max\(var\(--fs-|[\d.]+em$)", v.strip())]  # em: relative to a token; max: a floor at one
    colors = re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\([^)]*\)", css)
    # Screen widths in media queries; a list's own width in a container query is its columns' need, not a screen size
    widths = [w for w in re.findall(r"@media[^{]*\((?:max|min)-width:\s*(\d+)px\)", css) if int(w) not in SCREEN_WIDTHS]
    corners = [v.strip() for v in re.findall(r"border-radius:\s*([^;}]+)", css) if re.search(r"\d+px", re.sub(r"\b0(px)?\b", "", v))]
    lifts = [v.strip() for v in re.findall(r"box-shadow:\s*([^;}]+)", css) if re.fullmatch(r"\s*0 \d{2}px \d{2}px var\(--shadow\)\s*", v)]
    return {"text sizes": sizes, "colors": colors, "screen widths": widths, "corners": corners, "shadows": lifts}


def test_every_kind_of_field_is_styled():
    """Oct 31: a number box and a file picker were the browser's own, grey and square, on Manage's pages."""
    types = set()
    for p in (Path(__file__).parent.parent / "app" / "templates").rglob("*.html"):
        types.update(re.findall(r'<input[^>]*\stype="(\w+)"', p.read_text()))
    for t in types - {"hidden", "checkbox", "radio", "range", "submit"}:
        assert f"input[type={t}]" in CSS, f'<input type="{t}"> has no style in app.css'


def test_stylesheet_uses_the_tokens():
    for kind, values in offenders().items():
        assert not values, f"One-off {kind} in app.css: {sorted(set(values))}. Use a token from :root (docs/DESIGN.md › Visual system), or add one on purpose."


def test_tokens_are_defined_once():
    root = re.search(r":root\s*\{([^}]*)\}", CSS).group(1)
    names = re.findall(r"(--[\w-]+)\s*:", root)
    assert len(names) == len(set(names))
    for t in ("--fs-xs", "--fs-sm", "--fs-md", "--fs-lg", "--fs-xl", "--fs-2xl", "--sp-1", "--r-md", "--control-h"):
        assert t in names


def test_pages_use_the_components_not_inline_styles():
    """DESIGN.md › Rules for every page: no inline spacing. Brett, 2026-10-23, for Manage pages; every page since
    2026-10-27 (the spacing helpers in app.css instead). Allowed: a value worked out per item (a diagram's positions,
    its size), and the Design system page, whose samples draw each token."""
    from pathlib import Path

    templates = Path(__file__).resolve().parent.parent / "app" / "templates"
    found = {}
    for p in templates.glob("*.html"):
        if p.name in ("design.html", "design_askdnd.html"):
            continue
        fixed = [v for v in re.findall(r'\sstyle="([^"]*)"', p.read_text()) if "{{" not in v]
        if fixed:
            found[p.name] = fixed
    assert not found, f"Inline styles (use a component or a spacing helper, DESIGN.md › Space): {found}"


def test_every_table_scrolls_in_its_own_frame():
    """A table can be wider than a phone; it scrolls inside .table-scroll, never the whole page (DESIGN.md › Narrow screens)."""
    import re

    templates = Path(__file__).parent.parent / "app" / "templates"
    for f in templates.glob("*.html"):
        for m in re.finditer(r"<table\b", f.read_text()):
            before = f.read_text()[max(0, m.start() - 120):m.start()]
            assert 'class="table-scroll' in before, f"{f.name}: a <table> outside <div class=\"table-scroll\">"


FONTS = {"--sans": "Inter", "--cond": "Roboto Condensed", "--tale-cap": "Cormorant Garamond"}


def test_only_askdnds_three_fonts():
    """A standing rule (Brett, Nov 13, on the design grade's mockup: "limit the number of fonts used to the ones we
    have selected"; docs/DESIGN.md › Fonts): Inter for everything, Roboto Condensed for the logo and small uppercase
    labels, Cormorant Garamond for the tale's flourishes. The serif that quoted answers used was hard to read and is
    gone. A font is set only through these three tokens, and the pages load only these three."""
    root = re.search(r":root\s*\{([^}]*)\}", CSS).group(1)
    families = dict(re.findall(r"(--[\w-]+)\s*:\s*\"?([A-Z][\w ]+?)\"?,", root))
    assert {k: v for k, v in families.items() if k in FONTS or re.search(r"serif|Inter|Garamond|Palatino", v)} == FONTS
    css = _without_tokens(CSS)
    stray = [v.strip() for v in re.findall(r"font-family:\s*([^;}]+)", css) if not re.fullmatch(r"(var\((--sans|--cond|--tale-cap)(, inherit)?\)|inherit)", v.strip())]
    stray += [v.strip() for v in re.findall(r"(?<![-\w])font:\s*([^;}]+)", css)
              if not re.search(r"(var\((--sans|--cond|--tale-cap)\)|inherit)\s*$", v.strip())]
    assert not stray, f"A font outside askdnd's three in app.css: {stray}. Use var(--sans), var(--cond) or var(--tale-cap)."
    app = Path(__file__).parent.parent / "app"
    for p in [*(app / "templates").rglob("*.html"), app / "static" / "app.js"]:
        if "email" in p.parts:
            continue  # an email can't load web fonts: it names Inter with the system's own after it
        text = p.read_text()
        assert not re.search(r"font-family\s*:|(?<![-\w.])font\s*:\s*[^;\"']*\b(serif|sans-serif|monospace)\b", text), f"{p.name} sets a font itself: use the tokens in app.css"
        for link in re.findall(r"fonts\.googleapis\.com/css2\?([^\"']+)", text):
            loaded = {f.replace("+", " ").split(":")[0] for f in re.findall(r"family=([^&]+)", link)}
            assert loaded == set(FONTS.values()), f"{p.name} loads {sorted(loaded)}"


def test_every_count_is_the_one_count():
    """One way for each thing (CLAUDE.md): a number beside a tab, heading or See all link is `count_pill` (_lists.html),
    never a hand-made `<span class="count">`, so the Count's look changes in one place (Battle and Sheet, Brett's note
    84, Nov 17). A count a script keeps current keeps the class and says so here."""
    live = {"your_notes.html", "_lists.html", "design.html", "design_askdnd.html"}  # (Your notes' tabs, the Filters fold, the design pages' samples)
    made = [f"{p.name}:{n}" for p in (Path(__file__).parent.parent / "app" / "templates").rglob("*.html") if p.name not in live
            for n, line in enumerate(p.read_text().splitlines(), 1) if re.search(r'class="count[" ]', line)]
    assert not made, f"Use count_pill(n) from _lists.html: {made}"


def test_the_design_system_draws_either_mode_and_finds_a_piece(admin):
    """Brett's pick DS1 (docs/mockups/backstage-round-4/, Nov 25): a Table · Backstage switch, sizes read from the page as
    drawn, a search, and every section in the jump row."""
    import re

    page = admin.get("/manage/design").text
    assert 'data-ds-mode="table"' in page and 'data-ds-mode="backstage"' in page and "data-ds-px" in page
    assert 'class="ds-find"' in page
    jump = page.split("data-ds-jump")[1].split("</nav>")[0]
    sections = set(re.findall(r'<section class="section" id="([a-z-]+)"', page))
    assert sections <= set(re.findall(r'href="#([a-z-]+)"', jump))


# Windows still to move onto the one window (Roadmap item 47, Brett's pick W1 A, Nov 25): the work left, which may only
# shrink. A window that moves leaves this list; a new window is built from _window.html from its first day.
WINDOWS_TO_MOVE: set[str] = set()  # (every window is on the one window: Roadmap item 47, step 3)
# The three immersive windows keep a head of their own (Brett's picks: the Spell Book's Concentration pill and Change
# spells, the Change window's reason chip and its reasons under the title, a Wild Shape form's picture, tags and Shift
# into it): their bodies and feet are the window's, their heads aren't yet. Item 47 named them; a fourth may not join.
IMMERSIVE_HEADS = {"_change_window.html", "_panel_form.html", "_spellbook.html"}


def test_every_window_is_the_one_window():
    """Roadmap item 47 (Brett, Nov 25: "fix these holistically"): a window's head, body and foot come from _window.html,
    so Save sits in its foot and the window fits what's in it, everywhere. Those still to move are listed above."""
    hand_made = {p.name for p in TEMPLATES.glob("*.html") if 'class="peek-head' in p.read_text() and p.name != "_window.html"}
    assert hand_made - WINDOWS_TO_MOVE <= IMMERSIVE_HEADS | WINDOWS_TO_MOVE, "A window's head of its own: " + str(sorted(hand_made - WINDOWS_TO_MOVE - IMMERSIVE_HEADS))
    assert hand_made >= IMMERSIVE_HEADS, f"Moved onto the one window: take it off IMMERSIVE_HEADS: {sorted(IMMERSIVE_HEADS - hand_made)}"
    hand_made -= IMMERSIVE_HEADS
    assert not hand_made - WINDOWS_TO_MOVE, f"A window built by hand: build it from _window.html's window(): {sorted(hand_made - WINDOWS_TO_MOVE)}"
    assert not WINDOWS_TO_MOVE - hand_made, f"Moved onto the one window: take it off WINDOWS_TO_MOVE: {sorted(WINDOWS_TO_MOVE - hand_made)}"


def test_a_window_on_the_one_window_opens_and_closes_its_own_boxes():
    """The review of #530: a window moved onto window() kept a stray </div> and an unclosed foot inside its body (the
    design system's sample panel), which drew the rest of its page inside the window. Each one's boxes balance."""
    for p in TEMPLATES.glob("*.html"):
        text = p.read_text()
        if 'import window %}' in text and "{% call window(" in text:
            assert text.count("<div") == text.count("</div>"), f"{p.name}: its <div>s don't close"


def test_every_tab_row_is_the_one_tab_bar():
    """Issue 144: Feedback, Development, a plan, Dice tuning, a document and Sessions had a second tab style (.sub-tabs)
    the design system didn't have. A tab row is .tabbar, its tabs buttons (parts of a page) or links (parts with their
    own address, `aria-current` on the open one); nothing brings the second style back."""
    root = Path(__file__).parent.parent / "app"
    used = [f"{p.relative_to(root)}" for p in [*root.joinpath("templates").rglob("*.html"), root / "static" / "app.js", root / "static" / "app.css"]
            if re.search(r"\bsub-tabs\b(?![^\n]*went)", p.read_text())]
    assert not used, used


def test_every_state_word_is_the_one_state_word():
    """Issue 149: a state said as a word (Failed, Stuck) is `state_word(key)` (app/states.py), never a hand-made
    `<span class="state-word …">` or a tone picked by hand, so its look changes in one place."""
    own = {"_admin_bits.html"}
    made = [f"{p.name}:{n}" for p in (Path(__file__).parent.parent / "app" / "templates").rglob("*.html") if p.name not in own
            for n, line in enumerate(p.read_text().splitlines(), 1) if re.search(r'class="state-word|\bsw-(ready|ask|failed|passed|claude|quiet|working)\b', line)]
    assert not made, f"Use state_word(key) (app/states.py): {made}"


def test_one_table_of_states_and_its_seven_tones():
    """Brett's pick 13A (docs/mockups/workshop-inventory/, Dec 1): one key table, one pill, few short words. Every state
    has one of the seven tones, each tone has its colour in app.css, and every key a template names is in the table (an
    unknown key would show itself, quietly)."""
    from app import states

    css = (Path(__file__).parent.parent / "app" / "static" / "app.css").read_text()
    assert {t for _, t in states.STATES.values()} <= set(states.TONES)
    assert all(re.search(rf"\.sw-{t}\b[^{{]*\{{", css) for t in states.TONES), "a tone without its colour"
    named = set()
    for p in TEMPLATES.rglob("*.html"):
        text = p.read_text()
        named |= set(re.findall(r'state_(?:word|line|tone|said)\("([^"]+)"', text))
        named |= {k + ":" for k in re.findall(r'state_(?:word|line|tone|said)\("([a-z]+):" ~', text)}
    kinds = {k.split(":")[0] + ":" for k in states.STATES if ":" in k}
    unknown = sorted(k for k in named if (k not in kinds if k.endswith(":") else k not in states.STATES))
    assert not unknown, f"Not in app/states.py: {unknown}"


def test_workshop_and_your_notes_build_their_fields_from_the_one_field():
    """Issue 145: 20 fields on Workshop's pages and Your notes were built by hand (`<label class="field">`) instead of the
    field piece (_form_bits.html `field`), so its name column, help and error slot didn't reach them. Nothing brings
    one back on Backstage's pages, Your notes or the note window."""
    root = Path(__file__).parent.parent / "app" / "templates"
    pages = [p for p in root.rglob("*.html") if p.name.startswith(("your_notes", "manage_", "admin_"))
             or p.name in ("_review_body.html", "_feedback_window.html")]  # (every Backstage field: phase 4)
    made = [f"{p.name}:{n}" for p in pages for n, line in enumerate(p.read_text().splitlines(), 1) if 'class="field' in line]
    assert pages and not made, f"Use {{% call field(name) %}} from _form_bits.html: {made}"


def test_one_group_of_filters_shows_open_and_several_fold():
    """Issue 53 (Brett's pick A on docs/mockups/battle-all-items/, Dec 1): with one group of filters there's nothing to
    choose between, so it shows open; it folds behind Filters only when there are several."""
    from app.templating import templates

    macro = templates.env.get_template("_lists.html").module.filters_above
    one = str(macro([{"key": "kind", "label": "Show only", "values": ["Spells", "Items"]}]))
    two = str(macro([{"key": "kind", "label": "Show only", "values": ["Spells"]}, {"key": "lvl", "label": "Level", "values": ["1st"]}]))
    assert "data-ls-above-one" in one and "data-ls-above-toggle" not in one and 'data-ls-value="Items"' in one
    assert "data-ls-above-toggle" in two and "data-ls-above-body" in two and "data-ls-above-one" not in two
    assert not str(macro([{"key": "kind", "label": "Kind", "values": ["People"]}])).strip()  # (one choice filters nothing)


def test_backstage_confirms_in_the_confirm_window():
    """Brett's pick 10A on docs/mockups/workshop-inventory/ (Dec 1): something you can't take back asks first in the one
    confirm window (data-confirm, _confirm_window.html), saying what will happen; never the browser's own box. Backstage's
    templates use no hx-confirm, and app.js calls no confirm() (askdnd's own pages keep theirs until phase 6)."""
    root = Path(__file__).parent.parent / "app"
    backstage = [p for p in (root / "templates").rglob("*.html") if p.name.startswith(("manage_", "admin_", "dm_", "_dm_"))
                 or p.name in ("_review_body.html", "_sync_window.html", "house_rules.html", "tool_corrections.html")]
    assert backstage and not [p.name for p in backstage if "hx-confirm" in p.read_text()]
    assert not re.search(r"(?<![\w.])confirm\(", (root / "static" / "app.js").read_text().replace("window.confirm", "confirm"))
    assert 'id="confirm-win"' in (root / "templates" / "_confirm_window.html").read_text()


def test_a_confirm_says_its_question_and_words_by_markers():
    """The review of #613 (CLAUDE.md, nothing decides by display text): the confirm window's title is data-confirm, its
    words data-confirm-words, its Go ahead data-confirm-go or the button as it reads; app.js cuts nothing out of words.
    So a data-confirm holds only its question, and a confirming button whose label ends in … names its Go ahead."""
    root = Path(__file__).parent.parent / "app"
    asks = [(p.name, m.group(1)) for p in (root / "templates").rglob("*.html") for m in re.finditer(r'data-confirm="([^"]*)"', p.read_text())]
    assert asks and not [(n, a) for n, a in asks if re.search(r"\?\s+\S", a)], "Put what happens in data-confirm-words"
    buttons = [(p.name, b) for p in (root / "templates").rglob("*.html") for b in re.findall(r"<button[^>]*data-confirm=[^>]*>.*?</button>", p.read_text())]
    assert not [(n, b) for n, b in buttons if re.search(r'…"? *(%}|<)', b.split(">", 1)[1]) and "data-confirm-go" not in b]
    js = (root / "static" / "app.js").read_text()
    confirm = js[js.index("Confirm first (Workshop"):js.index("const wordsOf")]
    assert "search(" not in confirm and ".replace(" not in confirm  # (no words parsed)


def test_backstage_says_nothing_matches_one_way():
    """Workshop's design system, phase 4: an empty list on Backstage is empty_state(), and what a search or a filter
    leaves is the one no_match(): no hand-made "Nothing matches." on a Backstage template."""
    root = Path(__file__).parent.parent / "app" / "templates"
    backstage = [p for p in root.rglob("*.html") if p.name.startswith(("manage_", "admin_", "dm_tools"))]
    made = [p.name for p in backstage if re.search(r"<p[^>]*>Nothing matches", p.read_text())]
    assert backstage and not made, made


# ---------------------------------------------------------------------------------------------------------- Workshop's guard
# Workshop's design system, phase 6 (Roadmap item 14; Brett's picks on docs/mockups/workshop-inventory/, Dec 1): every
# Backstage piece has one way, and nothing brings a second back. Backstage's templates are its pages (main.manage-page),
# what only they draw, and the windows Backstage's routes draw on their own; the Design system pages are left out (their
# samples draw every piece, askdnd's too). askdnd's own pages keep their pieces (docs/DESIGN.md).
DESIGN_PAGES = {"design.html", "design_askdnd.html", "_design_bits.html"}
BACKSTAGE_WINDOWS = {"_account_add.html", "_account_rename.html", "_book_panel.html", "_dm_item_window.html",
                     "_document_window.html", "_feature_use_window.html", "_house_rule_add.html", "_import_window.html",
                     "_new_campaign.html", "_sync_window.html", "_table_add.html", "_usage_window.html"}  # (drawn by Backstage's routes, never included by a page)
_REF = re.compile(r'{%-?\s*(?:include|from|import|extends)\s+"([^"]+)"')


def backstage_templates() -> list[Path]:
    """Backstage's pages, the parts only they draw (a part askdnd's pages draw too is shared, and keeps askdnd's rules), and
    Backstage's own windows."""
    refs = {p.name: set(_REF.findall(p.read_text())) for p in TEMPLATES.glob("*.html")}

    def reach(starts):
        seen, todo = set(), list(starts)
        while todo:
            if (n := todo.pop()) not in seen:
                seen.add(n)
                todo += refs.get(n, ())
        return seen

    pages = {p.name for p in TEMPLATES.glob("*.html") if "manage-page" in p.read_text()} - DESIGN_PAGES
    askdnds = {n for n in refs if not n.startswith("_") and n not in pages | DESIGN_PAGES}
    own = reach(pages) - reach(askdnds) - {"base.html"}
    return sorted(TEMPLATES / n for n in own | BACKSTAGE_WINDOWS)


# Each rule: what it finds, and why it's one way (Brett's Dec 1 picks). A line it finds fails, unless the inventory recorded
# the exception (EXCEPTIONS below). An empty line is a list's (a <p> or <div>); a table cell's "No campaign yet" is its value.
WORKSHOP_RULES = {
    "a <dl> other than facts()": (r'<dl\b(?![^>]*\bclass="facts\b)',
                                  "Facts, the one way (pick 2A on docs/mockups/workshop-design-system/): _admin_bits.html facts(rows, layout)"),
    "a heading of its own": (r'<h[1-6]\b[^>]*\bclass="(?!(?:plabel|group-label|nt-h)\b)',
                             "One section heading (.plabel), one small group label (.group-label) and the window's title (.nt-h): the inventory's verdict"),
    "a state pill by hand": (r'class="tag\b[^"]*\b(?:draft|done|published|edited|new)\b|class="(?:ov-state|tl-\w+)',
                             "One table of states, one pill (pick 13A): state_word(key) from app/states.py, never a tag in a status colour"),
    "an empty line by hand": (r'<(?:p|div)\b[^>]*class="(?:note|muted|faint)[^"]*"[^>]*>\s*(?:No|Nothing)\b[^<]*\b(?:yet|here|matches)\b',
                              "One empty state: empty_state(what) or no_match() from _lists.html (phase 4)"),
    "the browser's own confirm box": (r'\bhx-confirm=|\bconfirm\(',
                                      "Something you can't take back asks in the one confirm window, data-confirm (pick 10A), never the browser's box"),
    "a .tl list": (r'class="tl\b', "One timeline everywhere (pick 14A): _timeline.html timeline()"),
    "a field by hand": (r'<label\b[^>]*class="field\b', "The one field (Roadmap item 47, pick F1 B): {% call field(name) %} from _form_bits.html"),
}
EXCEPTIONS: set[tuple[str, str]] = set()  # (a recorded exception: (template, rule))


def test_backstage_draws_only_workshops_pieces():
    """A standing rule (Brett's picks on Workshop's design system, Dec 1: one way for each thing, "few, short state words"):
    no Backstage template brings back a variant the build folded. Each rule says the one way to use instead."""
    files = backstage_templates()
    assert len(files) > 40 and TEMPLATES / "manage_askdnd.html" in files and TEMPLATES / "character.html" not in files
    found = [f"{p.name}:{n} {name}: use {why}" for p in files for name, (rx, why) in WORKSHOP_RULES.items() if (p.name, name) not in EXCEPTIONS
             for n, line in enumerate(p.read_text().splitlines(), 1) if re.search(rx, line)]
    assert not found, "\n".join(found)


def test_every_state_word_has_one_tone():
    """Workshop's design system, phase 6 (the near-duplicates phase 2 found): a word is one colour wherever it shows, so
    Building, Ready and Waiting read the same on every page, and waiting on you is said one way, Yours. Next is the one
    word whose colour says whose it is (yours amber, Claude's violet); Deploys' Paused pill is amber because nothing merges
    while it's on; Tidy up's Retired and Withdrawn are green as what it did, which you can undo."""
    from collections import defaultdict

    from app import states

    tones = defaultdict(set)
    for key, (w, t) in states.STATES.items():
        if key not in ("step:brett", "step:claude", "deploys:frozen") and not key.startswith("tidy:"):
            tones[w].add("ready" if t == "working" else t)  # (working is ready's blue, moving)
    assert not {w: t for w, t in tones.items() if len(t) > 1}
    assert "Waiting on you" not in {w for w, _ in states.STATES.values()}


def test_no_token_names_itself():
    """A token whose value names itself (`--lift: var(--lift)`) is empty, and everything using it silently loses it:
    menus, windows and corner cards had no shadow from Oct 31 to Dec 4 (issue 250)."""
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    selfish = [m.group(1) for m in re.finditer(r"(--[\w-]+)\s*:([^;}]*)", css) if f"var({m.group(1)})" in m.group(2).replace(" ", "")]
    assert not selfish, selfish
