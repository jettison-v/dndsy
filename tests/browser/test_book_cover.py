"""A rule book's cover (Backstage › Rule books; issue 117): the shape of D&D Beyond's own book images, and a picture
shown whole, never cut off (issue 196, Brett: "The book's picture dimensions/aspect ratio should match those of the D&D
Beyond book images. That image is getting cut off.")."""

DDB = 250 / 327  # (D&D Beyond's library draws each book 250 × 327)


def test_a_books_cover_has_ddbs_shape_and_shows_a_picture_whole(people, server):
    admin = people("admin")
    page = admin.open("/manage/books")
    page.locator('tr[data-book-key="mm-2024"]').click()
    cover = page.locator("[data-book-panel] .book-cover").first
    cover.wait_for()
    box = cover.bounding_box()
    assert abs(box["width"] / box["height"] - DDB) < 0.004, box
    # (a picture of another shape, as an upload might be: drawn whole inside the cover, with nothing cut off)
    shown = cover.evaluate("""async el => {
      const c = document.createElement('canvas'); c.width = 200; c.height = 300;
      const img = new Image(); img.src = c.toDataURL(); await img.decode();
      el.classList.add('photo'); el.replaceChildren(img);
      const r = img.getBoundingClientRect(), b = el.getBoundingClientRect();
      return {fit: getComputedStyle(img).objectFit, w: r.width, h: r.height, boxW: b.width, boxH: b.height}; }""")
    assert shown["fit"] == "contain", shown  # (scaled to fit inside, never cropped to fill)
    assert abs(shown["w"] - shown["boxW"]) < 1 and abs(shown["h"] - shown["boxH"]) < 1, shown  # (across the whole cover)
    assert not admin.errors, admin.errors


def test_a_cover_is_never_framed_and_its_window_shows_it_whole(people, server, tmp_path):
    """Issue 271 (Brett: "The preview page should be passed the correct aspect ratio … You can see they are cut off"):
    a cover is shown whole on Rule books (issue 196), so it skips the square framing step; its Picture window shows it
    whole, in the cover's shape."""
    from tests.test_pictures import png

    pic = tmp_path / "cover.png"
    pic.write_bytes(png(900, 600))  # (a wide picture: a square cut would lose its sides)
    admin = people("admin")
    page = admin.open("/manage/books")
    page.locator('tr[data-book-key="mm-2024"]').click()
    page.locator('[data-do="book-cover"]').click()
    page.locator("[data-pw-file]").set_input_files(str(pic))
    with page.expect_navigation():
        page.locator(".pw-form button[type=submit]").first.click()  # (saved at once: no framing step)
    page.locator('tr[data-book-key="mm-2024"]').click()
    page.locator('[data-do="book-cover"]').click()
    shown = page.locator(".pw-now .pw-cover")
    shown.wait_for()
    box = shown.bounding_box()
    assert abs(box["width"] / box["height"] - DDB) < 0.01, box
    assert shown.evaluate("i => getComputedStyle(i).objectFit") == "contain"  # (whole, never cropped)
    assert page.locator("[data-pw-stage]").count() == 0
    assert not admin.errors, admin.errors
