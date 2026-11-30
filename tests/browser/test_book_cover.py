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
