"""Backstage › Global › Roadmap (Brett's picks, Nov 20, docs/mockups/roadmap-in-askdnd/): the ideas that need discussion,
in Brett's one order, for Brett and Claude only.

- **The Roadmap** (`/manage/roadmap`): the items by section (Now, Next, Later, Paused), each with its stage (worked out
  from what's true: an Idea, its Scope waiting for Brett's OK, Scope agreed, Building), size, steps done and next step;
  drag to reorder (the order Claude follows); + New idea; History: shipped and not doing.
- **An item's page** (`/manage/roadmap/<id>`): Scope (the latest version, earlier ones a click away, Brett's additions
  beside it with Claude's answers, Add to this item…, Scope looks right), Steps (a checklist, each Brett's or Claude's;
  Brett ticks his), Plans (its areas, in Development), Updates (its events).

The conversation stays in chat; Claude writes what was decided onto the item (`feedback.py roadmap`). Every change goes
through app/fft/rules.py."""

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app import config, web
from app.db import get_db
from app.fft import rules, taxonomy, testing_page, views, work_page
from app.fft.models import FftAddition, FftArea, FftEvent, FftIssue, FftItem, FftQuestion, FftScope, FftStep
from app.templating import templates

router = APIRouter()
ROADMAP = "/manage/roadmap"
SECTION_SAID = {"now": "Now", "next": "Next", "later": "Later", "paused": "Paused", "shipped": "Shipped", "not_doing": "Not doing"}
STAGE = {"idea": ("Idea", "quiet"), "asked": ("Scoping", "claude"), "scoping": ("Scope: your OK", "ask"), "revising": ("Scope: Claude's", "claude"), "agreed": ("Scope agreed", "claude"),
         "building": ("Building", "claude"), "paused": ("Paused", "quiet"), "shipped": ("Shipped", "passed"),
         "not_doing": ("Not doing", "quiet")}
TABS = (("scope", "Scope"), ("mockups", "Mockups"), ("evidence", "Evidence"), ("build", "Build"), ("activity", "Activity"))  # (Brett's comments on The Roadmap Module, Dec 1)
OLD_TABS = {"steps": "build", "plans": "build", "updates": "activity", "history": "activity", "why": "activity"}  # (a link to one of the old tabs opens its new one)
HISTORY = {"version": ("item_scope", "item_agreed", "item_changes", "item_scope_asked"), "decision": ("question_asked", "question_answered", "question_withdrawn"),
           "comment": ("item_addition", "item_comments", "item_answered", "item_review"), "build": ("item_step", "item_step_done", "item_step_open", "item_step_removed", "item_next")}  # (History's filters, Roadmap item 55)


def _admin(request: Request):
    return testing_page._admin(request)


def stage(db: Session, it: FftItem, scope: FftScope | None) -> str:
    if it.section in ("shipped", "not_doing", "paused"):
        return it.section
    if scope is None:
        return "asked" if it.scope_asked_at else "idea"  # (Scope it: Brett asked for its scope, Nov 21)
    if scope.agreed_at is None:
        return "revising" if scope.changes_at else "scoping"  # (Needs changes…: Claude's turn, issue 54)
    areas = db.scalars(select(FftArea).where(FftArea.item_id == it.id, FftArea.archived.is_(False)))
    return "building" if any(rules.area_open_issues(db, a) or rules.area_turn(db, a) != "done" for a in areas) else "agreed"


def row(db: Session, it: FftItem) -> dict:
    """One item, as a row: its stage, size, steps done, next step and whose."""
    scope = rules.latest_scope(db, it)
    s = stage(db, it, scope)
    steps = list(db.scalars(select(FftStep).where(FftStep.item_id == it.id).order_by(FftStep.place, FftStep.id)))
    first = next((x for x in steps if x.done_at is None), None)
    open_decisions = rules.decisions(db, it) if it.section in rules.ROADMAP_SECTIONS else []
    if open_decisions:  # (a decision first: the scope's OK is the last thing it asks, Roadmap item 55)
        nxt = ("brett", f"Decide: {open_decisions[0].text}" if len(open_decisions) == 1 else f"{len(open_decisions)} decisions, then the rest")
    elif s == "scoping":
        nxt = ("brett", f"OK its scope (version {scope.version})")
    elif s == "revising":
        nxt = ("claude", f"Answer your comments, write version {scope.version + 1}")
    elif s == "idea":
        nxt = ("claude", "Scope it")
    elif s == "asked":
        nxt = ("claude", "Write its scope · first in Claude's queue")
    elif first:
        nxt = (first.whose, first.text)
    else:
        nxt = ("", "")
    last = it.created_at
    for ev_at in db.scalars(select(FftEvent.at).where(FftEvent.thing == "item", FftEvent.thing_id == it.id).order_by(FftEvent.at.desc()).limit(1)):
        last = ev_at
    owed = len(open_decisions) + (1 if s == "scoping" else 0) + sum(1 for x in steps if x.done_at is None and x.whose == "brett")
    since = min([d.created_at for d in open_decisions] + ([scope.created_at] if s == "scoping" and scope else []), default=None)
    return {"it": it, "stage": s, "stage_said": STAGE[s], "scope": scope, "steps": len(steps), "done": sum(1 for x in steps if x.done_at),
            "next": nxt, "last": last, "status": it.status, "owed": owed, "since": since, "unsent": rules.unsent(db, it)}


def product_areas(db: Session, it: FftItem) -> list[str]:
    """The Product Areas an item's work touches: the Features of the issues in its plans (Roadmap item 55, piece 3)."""
    keys: list[str] = []
    for key in db.scalars(select(FftIssue.feature).join(FftArea, FftIssue.area_id == FftArea.id).where(FftArea.item_id == it.id, FftIssue.feature != "")):
        f = taxonomy.feature(key)
        if f and f.area not in keys:
            keys.append(f.area)
    return keys


def area_use(used: dict[str, int], key: str) -> int:
    """How often the table used one Product Area: its Features' Feature use names, from `host.table_use`."""
    a = taxonomy.area(key)
    return sum(used.get(name, 0) for f in (a.features if a else ()) for name in f.use)


def items(db: Session, history: bool = False) -> list[dict]:
    open_ = rules.ROADMAP_SECTIONS
    q = select(FftItem).where(FftItem.standing.is_(False))
    q = q.where(FftItem.section.not_in(open_)) if history else q.where(FftItem.section.in_(open_))
    rows = [row(db, it) for it in db.scalars(q.order_by(rules.item_rank(), FftItem.place, FftItem.id))]
    if not history:  # (how much the table used each item's Product Areas in 4 weeks, from Feature use: piece 3)
        from app.fft import host

        used = host.table_use(db)
        for r in rows:
            r["areas"] = [taxonomy.area(k).title for k in product_areas(db, r["it"])]
            r["use"] = sum(area_use(used, k) for k in product_areas(db, r["it"])) if r["areas"] else None
    if history:
        rows.sort(key=lambda r: r["it"].shipped_at or r["it"].created_at, reverse=True)
    return rows


def discuss(it: FftItem, sc: FftScope | None) -> dict:
    """Discuss with Claude (issue 54, Brett's pick Nov 20): a new Claude Code session with a message about this item
    filled in for him to read and send, on this Mac (claude://code/new, in the project's folder: Claude's app asks him to
    confirm it) or on claude.ai/code with the project's repo (a phone, the web). That session reads the item and writes
    what they decided back onto it, which reaches this session's inbox. Links: support.claude.com articles 14729294 and
    14898120."""
    n = it.id
    where = (f"its scope (version {sc.version}, " + ("waiting for my OK" if sc.agreed_at is None and sc.changes_at is None else
             "with changes I asked for" if sc.agreed_at is None else "agreed") + "), my comments, " if sc else "")
    msg = (f'Let\'s discuss askdnd\'s Roadmap item {n}, "{it.title}".\n\n'
           f"First read it: uv run python scripts/feedback.py roadmap {n} ({where}its steps). Then talk it through with me.\n\n"
           f"When we're done, write back onto the item what we decided: each point of mine as an addition "
           f'(feedback.py roadmap {n} add "…" --where discussion) with your answer (roadmap {n} answer …), and the scope\'s next '
           f'version with what changed (roadmap {n} scope … --changed "From our discussion: …"). Never say the scope looks '
           f"right: that's mine, in askdnd.")
    return links(msg)


def links(msg: str) -> dict:
    """The two ways to start a session with a message filled in: this Mac's Claude app, or claude.ai/code."""
    mac = {"q": msg} | ({"folder": config.DISCUSS_FOLDER} if config.DISCUSS_FOLDER else {})
    return {"message": msg, "mac": "claude://code/new?" + urlencode(mac), "web": "https://claude.ai/code/new?" + urlencode({"q": msg, "repo": config.DISCUSS_REPO})}


@router.get("/manage/roadmap/{item_id:int}/discuss")
def discuss_window(request: Request, item_id: int, db: Session = Depends(get_db)):
    user, denied = _admin(request)
    if denied:
        return denied
    it = db.get(FftItem, item_id)
    if it is None or it.standing:
        return HTMLResponse("This Roadmap item isn't here any more.", status_code=404)
    return templates.TemplateResponse(request, "_roadmap_discuss.html", {"label": f"Roadmap item {it.id}", "back_to": "this item",
                                                                         "d": discuss(it, rules.latest_scope(db, it))})


@router.get("/manage/roadmap")
def page(request: Request, history: int = 0, db: Session = Depends(get_db)):
    user, denied = _admin(request)
    if denied:
        return denied
    rows, finished = items(db), items(db, True)  # (shipped and not doing: the table's finished rows, behind Show finished;
    groups = [(k, SECTION_SAID[k], [r for r in rows if r["it"].section == k]) for k in rules.ROADMAP_SECTIONS]  # issue 174)
    db.commit()
    return templates.TemplateResponse(request, "fft_roadmap.html", {
        "rows": rows, "finished": finished, "groups": groups, "stage_said": STAGE, "section_said": SECTION_SAID, "move_to": rules.ROADMAP_SECTIONS,
        "yours": sum(1 for r in rows if r["owed"] or r["next"][0] == "brett"), "status": testing_page.status(db),
        "toast": request.session.pop("toast", None)})


@router.get("/manage/roadmap/new")
def new_window(request: Request):
    user, denied = _admin(request)
    if denied:
        return denied
    return templates.TemplateResponse(request, "_roadmap_new.html", {})


@router.post("/manage/roadmap")
def new(request: Request, title: str = Form(...), words: str = Form(""), section: str = Form("next"), db: Session = Depends(get_db)):
    """+ New idea: it lands as an Idea; Claude scopes it when it's next."""
    user, denied = _admin(request)
    if denied:
        return denied
    me = views.person(db, user)
    try:
        it = rules.new_idea(db, f"user:{me['id']}", title, words, section, user_id=me["id"])
    except rules.RuleError as e:
        raise HTTPException(400, e.words) from e
    db.commit()
    request.session["toast"] = "On the Roadmap as an idea: Claude scopes it when it's next"
    return RedirectResponse(f"{ROADMAP}/{it.id}", status_code=303)


@router.get("/manage/roadmap/{item_id:int}")
def item(request: Request, item_id: int, tab: str = "", ver: int = 0, db: Session = Depends(get_db)):
    user, denied = _admin(request)
    if denied:
        return denied
    it = db.get(FftItem, item_id)
    if it is None or it.standing:
        return HTMLResponse("This Roadmap item isn't here any more.", status_code=404)
    r = row(db, it)
    waits = rules.waits_on_brett(rules.latest_scope(db, it)) and it.section in rules.ROADMAP_SECTIONS
    tab = OLD_TABS.get(tab, tab)
    tab = tab if tab in dict(TABS) else ("build" if r["stage"] in ("building", "agreed") else "scope")  # (it opens on what's happening: the build once agreed, else the scope)
    scopes = list(db.scalars(select(FftScope).where(FftScope.item_id == it.id).order_by(FftScope.version)))
    shown = next((s for s in scopes if s.version == ver), scopes[-1] if scopes else None)
    adds = list(db.scalars(select(FftAddition).where(FftAddition.item_id == it.id).order_by(FftAddition.held.desc(), FftAddition.id.desc())))
    latest = scopes[-1] if scopes else None
    on_latest = [a for a in adds if latest and a.on_version == latest.version]
    lines: dict = {}
    for a in on_latest:
        if a.on_line and not a.on_line.startswith("q:"):
            lines.setdefault(a.on_line, []).append(a)
    answers = {int(a.on_line[2:]): a for a in reversed(on_latest) if a.on_line.startswith("q:") and a.on_line[2:].isdigit()}
    held = [a for a in adds if a.held]
    seen = next((x for x in reversed(scopes) if shown and x.version < shown.version and (x.agreed_at or x.changes_at)), None)
    fresh: set = set()  # (what changed since he last reviewed it: a line not in the version he last answered; piece 3)
    if seen is not None:
        before = {seen.what, *(seen.inside or []), *(seen.not_now or [])}
        every = [("what", shown.what), *((f"in:{i}", x) for i, x in enumerate(shown.inside or [])), *((f"not:{i}", x) for i, x in enumerate(shown.not_now or []))]
        fresh = {k for k, text in every if text not in before}
        if len(fresh) * 2 > len(every):
            fresh = set()  # (most of it new: a mark on every line says nothing, What changed says it; Brett, Dec 1)
    replies: dict = {}  # (each thread's replies under the comment that began it, oldest first: piece 3)
    for a in sorted(adds, key=lambda a: a.id):
        if a.reply_to:
            replies.setdefault(a.reply_to, []).append(a)
    resolved = {a.id for a in adds if not a.reply_to and rules.thread_resolved([a, *replies.get(a.id, [])])}
    on_lines_ids = [a.id for x in lines.values() for a in x] if shown is latest else []
    margin = shown is latest and any(a.id not in resolved for x in lines.values() for a in x if not a.reply_to)  # (the comments' margin only while one is open)  # (a line's comments show under it, not again after the scope: round 3)
    steps = list(db.scalars(select(FftStep).where(FftStep.item_id == it.id).order_by(FftStep.place, FftStep.id)))
    pick, frozen = rules.pick_next(db), rules.freeze_state(db)["on"]
    plans = [work_page.plan_row(db, a, pick, frozen)
             for a in db.scalars(select(FftArea).where(FftArea.item_id == it.id, FftArea.archived.is_(False)).order_by(FftArea.place, FftArea.id))]
    asked = [q.id for q in db.scalars(select(FftQuestion).where(FftQuestion.item_id == it.id))]
    events = list(db.scalars(select(FftEvent).where(or_(and_(FftEvent.thing == "item", FftEvent.thing_id == it.id),
                                                        and_(FftEvent.thing == "question", FftEvent.thing_id.in_(asked or [0]))))
                             .order_by(FftEvent.at.desc()).limit(200)))  # (its decisions' too: History's Decisions filter)
    who: dict = {}
    so_far = None if it.section == "not_doing" else rules.usage_shares(db).get(it.id)
    estimate = rules.usage_estimate(db, it.size) if it.size and it.section in rules.ROADMAP_SECTIONS else None
    import re

    own = re.compile(rf"^(Roadmap item |R){it.id}:\s*")  # (on its own page, its name needn't open every line)
    ev_rows = [(e, own.sub("", views.event_words(e)), work_page._who(db, e.actor, who)) for e in events]
    timeline = views.timeline(db, events, kind_of=lambda k: next((x for x, kinds in HISTORY.items() if k in kinds), "other"),
                              words=lambda e: own.sub("", views.event_words(e)))  # (the one timeline, Brett's pick B: Dec 1)
    decided = [d for d in rules.decisions(db, it, open_only=False) if d.answered_at is not None]
    from app.fft import host
    from app.fft.host import documents as _docs

    used = host.table_use(db)  # (Evidence: how the table used the item's Product Areas in 4 weeks, from Feature use; piece 3)
    evidence_use = [(taxonomy.area(k).title, area_use(used, k),
                     sorted(((f.title, n) for f in taxonomy.area(k).features if (n := sum(used.get(x, 0) for x in f.use))), key=lambda t: -t[1]))
                    for k in product_areas(db, it)]

    documents_with_links = _docs.with_links
    draft_comments, draft_answers = rules.review_drafts(db, it) if it.review_at else ([], [])  # (his review's bar: piece 2)
    from app.fft.models import FftPull

    plan_pulls = {}  # (each plan's pull requests in a word: live, merged, open; round 3's Build tab, Brett's pick 1A)
    pulls = list(db.scalars(select(FftPull).where(FftPull.area_id.in_([p["a"].id for p in plans] or [0]), FftPull.state != "closed")))
    for p in plans:
        got = [x for x in pulls if x.area_id == p["a"].id]
        n = {"live": sum(1 for x in got if x.live_at), "merged": sum(1 for x in got if x.state == "merged" and not x.live_at),
             "open": sum(1 for x in got if x.state == "open")}
        plan_pulls[p["a"].id] = " · ".join(f"{v} {k}" for k, v in n.items() if v)
    db.commit()
    return templates.TemplateResponse(request, "fft_roadmap_item.html", {
        "decisions": rules.decisions(db, it) if it.section in rules.ROADMAP_SECTIONS else [], "decided": decided,
        "timeline": timeline, "history": ev_rows,
        "docs": {d.doc_path: views.doc_of(d.doc_path) for d in decided + rules.decisions(db, it) if d.doc_path},
        "usage": {"so_far": so_far, "estimate": estimate} if so_far is not None or estimate else None,
        "it": it, "r": r, "tab": tab, "tabs": TABS, "scopes": scopes, "shown": shown, "latest": latest,
        "line_comments": lines if shown is latest else {}, "answers": answers, "question_keys": [f"q:{i}" for i in range(len(latest.questions) if latest else 0)], "held": held, "on_lines_ids": on_lines_ids, "replies": replies, "resolved": resolved, "fresh": fresh, "seen": seen, "margin": margin, "commented": bool(latest) and rules.commented_on(db, it, latest), "waits": waits,
        "open": it.section in rules.ROADMAP_SECTIONS,
        "adds": adds, "steps": steps, "plans": plans, "pages": mockup_rows(db, it, answers := page_answers(db, it)), "page_answers": answers, "section_said": SECTION_SAID, "sections": rules.ROADMAP_SECTIONS,
        "events": ev_rows,
        "use": evidence_use, "plan_pulls": plan_pulls, "lane_said": rules.LANE_SAID, "with_links": documents_with_links,
        "review": {"comments": len(draft_comments), "answers": len(draft_answers)} if it.review_at else None,
        "toast": request.session.pop("toast", None)})


@router.post("/manage/roadmap/{item_id:int}")
def change(request: Request, item_id: int, do: str = Form(...), words: str = Form(""), section: str = Form(""), step: int = Form(0),
           seen: int = Form(0), on: str = Form(""), addition: int = Form(0), back: str = Form(""), mode: str = Form(""),
           verdict: str = Form(""), question: int = Form(0), db: Session = Depends(get_db)):
    """Brett's presses on an item: a comment on its scope (a line, the whole, an answer to a question), Scope looks right,
    Needs changes…, take back a comment not sent, tick a step of his, Scope it (or Not now), move it, ship it."""
    user, denied = _admin(request)
    if denied:
        return denied
    it = db.get(FftItem, item_id)
    if it is None or it.standing:
        raise HTTPException(404)
    me = views.person(db, user)
    actor = f"user:{me['id']}"
    asked, back = back, f"{ROADMAP}/{it.id}" + ("?tab=scope" if do in ("comment", "drop", "changes", "agree", "scope_it", "not_now", "add", "review_send", "review_discard", "draft_edit", "reply") else "")  # (a press on the scope comes back to it: the review of #612)
    try:
        if do == "add":
            rules.add_to_item(db, actor, it, words, user_id=me["id"])
            said = "Added: Claude answers it here and writes the scope's next version"
        elif do == "comment":  # (Send now, or Start a review / Add to review: a draft only Brett sees; piece 2)
            a = rules.comment_on_scope(db, actor, it, words, on[:12], user_id=me["id"], draft={"review": True, "now": False}.get(mode))
            said = "Answer taken back" if a is None else "Added to your review: it goes when you send it" if a.held else "Sent to Claude: it answers here"
        elif do == "review_send":  # (the review bar: Send, Needs changes or Scope looks right, every draft with it)
            n = rules.send_review(db, actor, it, verdict if verdict in ("agree", "changes") else "", user_id=me["id"], seen=seen or None, words=words)
            said = {"agree": "Scope looks right: sent with your review", "changes": "Needs changes: sent with your review"}.get(verdict, f"Sent your review: {n} to Claude")
        elif do == "review_discard":
            rules.discard_review(db, it)
            said = "Review discarded: nothing was sent"
        elif do == "drop":
            a = db.get(FftAddition, addition)
            if a is None or a.item_id != it.id:
                raise HTTPException(404)
            rules.drop_held(db, a)
            said = "Draft deleted" if it.review_at else "Taken back"
        elif do == "reply":  # (a reply in a comment's thread: piece 3)
            to = db.get(FftAddition, addition)
            if to is None or to.item_id != it.id:
                raise HTTPException(404)
            a = rules.reply(db, actor, it, to, words, user_id=me["id"], draft={"review": True, "now": False}.get(mode))
            said = "Added to your review: it goes when you send it" if a.held else "Sent to Claude: it answers here"
        elif do == "draft_edit":  # (a draft comment reworded before its review is sent: piece 2)
            a = db.get(FftAddition, addition)
            if a is None or a.item_id != it.id:
                raise HTTPException(404)
            rules.edit_draft(db, a, words)
            said = "Draft saved"
        elif do == "undraft":  # (a draft answer taken out of the review: the decision waits again)
            q = db.get(FftQuestion, question)
            if q is None or q.item_id != it.id:
                raise HTTPException(404)
            rules.clear_draft_answer(db, q)
            said = "Draft answer deleted"
        elif do == "changes":
            sc = rules.ask_changes(db, actor, it, words, user_id=me["id"], seen=seen or None)
            said = f"Sent to Claude: it answers each comment here and writes version {sc.version + 1}"
        elif do == "agree":
            sc = rules.agree_scope(db, actor, it, user_id=me["id"], seen=seen or None)
            said = f"Scope version {sc.version} agreed: Claude writes its steps"
        elif do in ("tick", "untick"):
            st = db.get(FftStep, step)
            if st is None or st.item_id != it.id:
                raise HTTPException(404)
            rules.tick_step(db, actor, st, do == "tick")
            said = "Done" if do == "tick" else "Not done after all"
            back = "/manage/for-you" if asked == "/manage/for-you" else back + "?tab=build"  # (your step's Done is pressed in For you: back there; Brett, Dec 1)
        elif do in ("scope_it", "not_now"):  # (Scope it, Brett's pick Nov 21: first in Claude's queue, or back)
            rules.ask_scope(db, actor, it, do == "scope_it")
            said = "First in Claude's queue: its scope comes to For you for your OK" if do == "scope_it" else "Back in its place: Claude scopes it when it's next"
        elif do in ("hold", "unhold"):  # (Development's line, issue 62)
            rules.hold_item(db, actor, it, do == "hold")
            said = "Held below Development's line" if do == "hold" else "Back above Development's line"
            back = "/manage/work?tab=queue"  # (the Queue's hold: back to the Queue, not the Board)
        elif do == "move":
            rules.move_item(db, actor, it, section)
            said = f"Moved to {SECTION_SAID[section]}"
            if asked == ROADMAP:  # (pressed on the Roadmap list's section menu: back there, issue 201)
                back = ROADMAP
        elif do in ("ship", "not_doing"):
            rules.ship_item(db, actor, it, not_doing=do == "not_doing")
            said = "Shipped: it's in the Roadmap's History" if do == "ship" else "Not doing: it's in the Roadmap's History"
            back = ROADMAP
        else:
            raise HTTPException(400)
    except rules.RuleError as e:
        request.session["toast"] = web.notice(e.words, "warn")
        return RedirectResponse(back, status_code=303)
    db.commit()
    request.session["toast"] = said
    return RedirectResponse(back, status_code=303)


def pages(db: Session, it: FftItem) -> list[dict]:
    """The pages a Roadmap item points to, each opening inside askdnd (its why, next step, steps, additions and latest scope:
    issue 105, Brett's note Nov 23)."""
    from app.fft.host import documents

    sc = rules.latest_scope(db, it)
    words = [it.why or "", it.why_from or "", it.next_step or "", *(s.text for s in db.scalars(select(FftStep).where(FftStep.item_id == it.id))),
             *(f"{a.words} {a.answer_words or ''}" for a in db.scalars(select(FftAddition).where(FftAddition.item_id == it.id)))]
    if sc is not None:
        words += [sc.what or "", *(sc.inside or []), *(sc.not_now or []), *(str(q) for q in (sc.questions or []))]
    return documents.linked(*words)


def mockup_rows(db: Session, it: FftItem, answers: list[dict]) -> list[dict]:
    """The Mockups tab's rows (The Roadmap Module, Dec 1): each page with its version, how many comments it holds and one
    line on your picks, the whole answer one press away (it opens)."""
    from app.fft.host import documents
    from app.fft.models import FftDocComment, FftQuestion

    said = {a["page"]["id"]: a for a in answers}
    out = []
    for p in pages(db, it):
        e = documents.find(p["id"])
        src = e["source"] if e else ""
        a = said.get(p["id"])
        if a and a["picks"]:
            picks = "Your picks: " + ", ".join(str(x.get("label") or x.get("value")) for x in a["picks"])
        elif a:
            picks = "Answered"
        else:
            asked = src and db.scalar(select(FftQuestion.id).where(FftQuestion.doc_path == src, FftQuestion.answered_at.is_(None)).limit(1))
            picks = "Waiting on your picks" if asked else ""
        out.append({**p, "version": rules.doc_version(db, src) if src else 0, "picks": picks, "answer": a["q"].id if a else None,
                    "comments": db.scalar(select(func.count()).select_from(FftDocComment).where(FftDocComment.doc == src)) if src else 0})
    return out


def page_answers(db: Session, it: FftItem) -> list[dict]:
    """Your answers on the pages an item points to: each page's latest answered question, with its picks, your words and
    where you saved them (Brett, Nov 24: "I cannot even see my answers during the final approval"). Shown beside the
    scope you're asked to OK, in its window and on its page."""
    from app.fft.host import documents
    from app.fft.models import FftQuestion

    out = []
    for p in pages(db, it):
        e = documents.find(p["id"])
        if e is None:
            continue
        q = db.scalar(select(FftQuestion).where(FftQuestion.doc_path == e["source"], FftQuestion.answered_at.is_not(None),
                                                ~FftQuestion.answer_text.startswith("Withdrawn:")).order_by(FftQuestion.answered_at.desc()))
        if q is None:
            continue
        rest = q.answer_text.split("\n\n", 1)[1] if "\n\n" in q.answer_text else ("" if q.picks else q.answer_text)
        out.append({"page": p, "q": q, "picks": [x for x in (q.picks or []) if x.get("value")], "words": rest.strip(),
                    "where": "on claude.ai" if "(on claude.ai)" in q.answer_text.split("\n", 1)[0] else "in askdnd"})
    return out
