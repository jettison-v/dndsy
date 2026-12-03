"""Moving a Roadmap item between Now, Next and Later from the list (issue 201, Brett: "I had to click into the roadmap
item, navigate to a new page, select it from the ... menu, and I had to refresh the page"; his pick A on Order and
Sections): drag it into another section, or press its section menu, and it's there at once, the page never reloading."""

from sqlalchemy import create_engine, text


def _items(url):
    engine = create_engine(url)
    with engine.begin() as conn:
        ids = [conn.execute(text("INSERT INTO fft_items (title, place, section, standing, next_whose, next_step, workspace_id) "
                                 "VALUES (:t, :p, :s, false, '', '', 1) RETURNING id"), {"t": t, "p": p, "s": s}).scalar()
               for t, p, s in (("Comments reach askdnd", 1, "now"), ("A nightly cleanup", 2, "now"), ("The table, what's left", 3, "next"))]
    engine.dispose()
    return ids


def section_of(page, item):
    return page.evaluate(f"document.querySelector('tr[data-item=\"{item}\"]').closest('tbody').dataset.section")


def test_an_item_moves_between_sections_by_drag_or_menu_without_a_reload(people, server, browser_db):
    a, b, c = _items(browser_db[0])
    admin = people("admin")
    page = admin.open("/manage/roadmap")
    page.evaluate("window.__same = document.body")
    # (its section menu: one press, there at once)
    page.locator(f'tr[data-item="{c}"] .rm-move > summary').click()
    page.locator(f'tr[data-item="{c}"] [data-move-to="now"]').click()
    page.wait_for_function(f"document.querySelector('tr[data-item=\"{c}\"]').closest('tbody').dataset.section === 'now'")
    page.locator(f'tr[data-item="{b}"] .rm-move > summary').click()
    page.locator(f'tr[data-item="{b}"] [data-move-to="next"]').click()
    page.wait_for_function(f"document.querySelector('tr[data-item=\"{b}\"]').closest('tbody').dataset.section === 'next'")
    # (a drag from Now into Next: the grip onto the lower half of Next's row, once the page's new copy is in)
    page.wait_for_function("!document.documentElement.dataset.pressing")
    target = page.locator(f'tr[data-item="{b}"]')
    target.wait_for(state="visible")
    box = target.bounding_box()
    assert box, "Next's row has no box"
    page.locator(f'tr[data-item="{a}"] .wk-grip .grip').drag_to(target, target_position={"x": 40, "y": box["height"] - 4})
    page.wait_for_function(f"document.querySelector('tr[data-item=\"{a}\"]').closest('tbody').dataset.section === 'next'")
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:  # (kept: askdnd has it in Next)
        for _ in range(50):
            if conn.execute(text("SELECT section FROM fft_items WHERE id = :i"), {"i": a}).scalar() == "next":
                break
            page.wait_for_timeout(100)
        assert conn.execute(text("SELECT section FROM fft_items WHERE id = :i"), {"i": a}).scalar() == "next"
    engine.dispose()
    page.wait_for_function(f"""document.querySelector('tr[data-item="{a}"]').closest('tbody').dataset.section === 'next'""")  # (redrawn in its new section: the section column left the list, Brett Dec 1)
    assert page.evaluate("window.__same === document.body"), "the page reloaded"
    assert not admin.errors, admin.errors
