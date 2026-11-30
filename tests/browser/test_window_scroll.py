"""A window scrolls as one (issue 267, Brett: "The whole modal should scroll instead of the Finds and Run tables."):
a table in a window keeps its full height; only the window scrolls. And nothing in it is drawn over anything else
(issue 273, Brett: "The tables overlap": the findings table ran over the words and the Runs table under it)."""

from datetime import timedelta
from itertools import pairwise

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.fft import rules

# (a real week's review, as Go over the week handed it back on Nov 30: many findings, what it covered and didn't, and
# a run before it, so every part of the window is there)
LONG = "Code: " + ", ".join(f"#{n}" for n in range(500, 560)) + "; Workshop and the design system read in depth."


def _runs(browser_db, findings: int) -> int:
    engine = create_engine(browser_db[0])
    with Session(engine) as db:
        ids = []
        for k, n in ((1, 4), (0, findings)):  # (one earlier run, then this one: the Runs table under it)
            run = rules.ask_review(db, "claude", "every_number")
            db.flush()
            run.state, run.started_at, run.ended_at = "done", rules.now() - timedelta(days=k), rules.now() - timedelta(days=k)
            run.result = {"summary": "Findings read as one. " * 6, "numbers": {"found": n, "fixed": 0, "picks": 0, "open": n},
                          "covered": LONG, "missed": LONG,
                          "findings": [{"what": f"Finding {m}: something read in a pull request, said in a line or two", "became": "issue",
                                        "ref": f"i{m}"} for m in range(1, n + 1)]}
            db.commit()
            ids.append(run.id)
    engine.dispose()
    return ids[-1]


def _open(people, findings: int, browser_db):
    rid = _runs(browser_db, findings)
    admin = people("admin")
    page = admin.open("/manage/work?tab=scheduled")
    page.locator(f'a[href="/manage/work/reviews/runs/{rid}"]').first.click()
    page.locator(".peek [data-result-over-time]").wait_for()
    return admin, page


def test_a_review_results_tables_keep_their_full_height(people, server, browser_db):
    admin, page = _open(people, 15, browser_db)
    sizes = page.evaluate("[...document.querySelectorAll('.peek .table-scroll')].map(s => [s.clientHeight, s.scrollHeight])")
    assert sizes and all(abs(c - s) <= 1 for c, s in sizes), sizes  # (each table whole: nothing scrolls inside it)
    assert not admin.errors, admin.errors


def test_nothing_in_a_review_result_is_drawn_over_anything_else(people, server, browser_db):
    """Issue 273: each part of the window starts below the one before it, however long the findings are."""
    admin, page = _open(people, 17, browser_db)
    parts = page.evaluate("""() => [...document.querySelector('.peek .peek-body').children].map(e => {
        const r = e.getBoundingClientRect(); return {what: e.tagName + '.' + e.className, top: r.top, bottom: r.bottom}; })""")
    for a, b in pairwise(parts):
        assert b["top"] >= a["bottom"] - 1, (a, b)  # (the next part starts where this one ends, never inside it)
    assert not admin.errors, admin.errors
