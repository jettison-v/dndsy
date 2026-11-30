"""A window scrolls as one (issue 267, Brett: "The whole modal should scroll instead of the Finds and Run tables."):
a table in a window keeps its full height; only the window scrolls."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.fft import rules


def test_a_review_results_tables_keep_their_full_height(people, server, browser_db):
    engine = create_engine(browser_db[0])
    with Session(engine) as db:
        run = rules.ask_review(db, "claude", "every_number")
        db.flush()
        run.state, run.started_at, run.ended_at = "done", rules.now(), rules.now()
        run.result = {"summary": "Fifteen findings.", "numbers": {"found": 15, "fixed": 0, "picks": 0, "open": 15},
                      "findings": [{"what": f"Finding {n}: something read in a pull request", "became": "issue", "ref": f"i{n}"} for n in range(1, 16)]}
        db.commit()
        rid = run.id
    engine.dispose()
    admin = people("admin")
    page = admin.open("/manage/work?tab=scheduled")
    page.locator(f'a[href="/manage/work/reviews/runs/{rid}"]').first.click()
    page.locator(".peek .table-scroll").first.wait_for()
    sizes = page.evaluate("[...document.querySelectorAll('.peek .table-scroll')].map(s => [s.clientHeight, s.scrollHeight])")
    assert sizes and all(abs(c - s) <= 1 for c, s in sizes), sizes  # (each table whole: nothing scrolls inside it)
    assert not admin.errors, admin.errors
