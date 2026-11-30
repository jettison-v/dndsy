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


def test_framing_a_cover_uses_the_covers_shape_and_fills_it(people, server, tmp_path):
    """Issue 271 (Brett: "The preview page should be passed the correct aspect ratio based on what category of images
    is being uploaded"): framing a rule book's cover draws the cover's 250 × 327 frame and preview, the picture filling
    the frame with nothing cut short inside it; a square stays square."""
    from tests.test_pictures import png

    pic = tmp_path / "cover.png"
    pic.write_bytes(png(600, 800))
    admin = people("admin")
    page = admin.open("/manage/books")
    page.locator('tr[data-book-key="mm-2024"]').click()
    page.locator('[data-do="book-cover"]').click()
    page.locator("[data-pw-file]").set_input_files(str(pic))
    page.locator(".pw-form button[type=submit]").first.click()
    stage = page.locator('[data-pw-stage][data-shape="cover"]')
    stage.wait_for()
    page.wait_for_function("(() => { const i = document.querySelector('[data-pw-stage] img'); return i && i.complete && i.naturalWidth && i.style.width; })()")
    got = stage.evaluate("""s => { const i = s.querySelector('img'), a = s.getBoundingClientRect();
      return {ratio: a.width / a.height, covers: i.offsetLeft <= 0 && i.offsetTop <= 0
        && i.offsetLeft + i.offsetWidth >= s.clientWidth - 1 && i.offsetTop + i.offsetHeight >= s.clientHeight - 1}; }""")  # (inside its border)
    assert abs(got["ratio"] - DDB) < 0.01 and got["covers"], got
    band = page.locator('[data-pw-band][data-shape="cover"]').bounding_box()
    assert abs(band["width"] / band["height"] - DDB) < 0.01, band
    assert not admin.errors, admin.errors
