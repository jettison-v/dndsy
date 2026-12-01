"""The one timeline (Brett's pick B, Dec 1; docs/DESIGN.md › Timeline): its search and its filters, in a browser, on the
Design system's sample (made-up events: two days, one folded line)."""


def test_the_timeline_searches_its_lines_and_filters_by_kind(people, server):
    """A search finds a line by its words, a folded one's too, and a day with nothing showing loses its heading; a
    filter keeps one kind (the review of #613: its search had matched nothing)."""
    admin = people("admin")
    page = admin.open("/manage/design")
    tl = page.locator('[data-ds="timeline"] [data-timeline]')
    shown = lambda sel: tl.locator(sel).evaluate_all("els => els.filter(e => e.checkVisibility()).length")
    assert shown(".otl-ev") == 9 and shown(".ls-grouphead") >= 1
    tl.locator("[data-ls-search]").fill("renaming")
    page.wait_for_function("() => [...document.querySelectorAll('[data-ds=timeline] .otl-ev')].filter(e => e.checkVisibility()).length === 1")
    assert shown(".ls-grouphead") == 1
    tl.locator("[data-ls-search]").fill("")
    tl.locator('.ls-chip[data-ls-value="build"]').click()
    page.wait_for_function("() => [...document.querySelectorAll('[data-ds=timeline] .otl-ev')].filter(e => e.checkVisibility()).length === 4")
    tl.locator("[data-ls-search]").fill("claimed")  # (a folded line is found by what it holds)
    page.wait_for_function("() => [...document.querySelectorAll('[data-ds=timeline] .otl-ev')].filter(e => e.checkVisibility()).length === 1")
    tl.locator("[data-ls-search]").fill("")
    assert all("Pull request" in w or "Live" in w for w in tl.locator(".otl-ev").evaluate_all("els => els.filter(e => e.checkVisibility()).map(e => e.textContent)"))
