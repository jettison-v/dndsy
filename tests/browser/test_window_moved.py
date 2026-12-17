"""A window whose page has moved (an old Workshop page, now Workshop Vibes': app/fft/host.py `forward` answers a window's
fetch with HX-Redirect): it goes to the page's new home, and its link's own address never overrides that (issue 328,
the review of #619: the window's fallback sent it back to the link)."""


def test_a_moved_windows_redirect_wins_over_its_links_fallback(people, server):
    admin = people("admin")
    page = admin.open("/help")
    # (a stand-in for askdnd's forward: no Workshop Vibes address in tests, so the answer is made here)
    page.route("**/moved-window-stand-in", lambda route: route.fulfill(status=204, headers={"HX-Redirect": "/help?moved=1"}))
    page.evaluate("""() => {
      const a = Object.assign(document.createElement('a'), { href: '/campaign', textContent: 'A moved window' });
      a.dataset.modalUrl = '/moved-window-stand-in';
      a.id = 'moved-link';
      document.querySelector('main').prepend(a);
    }""")
    page.locator("#moved-link").click()
    page.wait_for_url("**/help?moved=1")
    page.wait_for_load_state("networkidle")  # (a fallback, were there one, follows straight after: it mustn't move the page again)
    assert page.url.endswith("/help?moved=1")
