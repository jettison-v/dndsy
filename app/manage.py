"""The Manage area: one list of its pages, in two groups, and the Needs you page.

- **The campaign** (the DM, reviewers, admins): pages about one campaign, always at its own address
  (/c/<campaign>/manage/…), so they can't act on the wrong one (app/campaign_paths.py sends plain addresses there).
- **askdnd** (admins): pages that are the same for every campaign, at /manage/….

Who may open each page is in app/access.py (`allows()`), through app/auth.py's checks. Old addresses (/admin/…,
/suggestions) are gone: since 2026-10-23 every page has one address.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import access, config, review, vtt, web
from app.auth import (
    _allows,
    can_moderate,
    can_see_table,
    current_user,
    is_admin,
    is_dm,
    is_reviewer,
)
from app.db import get_db
from app.linking import Linker
from app.templating import templates

router = APIRouter()

CAMPAIGN, ASKDND = "campaign", "askdnd"
# The one list of Backstage's pages (its two halves: this campaign's and Global's) (The Three Menus, Brett approved all six parts, Nov 13,
# docs/mockups/menus/; The DM's Workspace, Brett chose B, Nov 13, docs/mockups/dm-workspace/): (key, label, address,
# what it's for, group, section, who may open it, extra addresses that belong to it). Each menu, each page's list down
# the left and Manage's home are drawn from it: the same groups, names and order. A group shows its most used pages
# (IN_MENU) and the rest on its own line of small links. A campaign page's address is under the campaign's
# (/c/<campaign>/…). **Who may open a page is a rule's name** in app/access.py `allows()` (Brett, Nov 13: "make sure
# the permission structure is robust and flexible", since what an admin may see may need narrowing): changing who sees
# a page is one line there, and the Table's access chart, the menus and the pages' own checks all follow it.
AFTER, NEXT, TABLE = "After the game", "The next game", "The table"
GENERAL, PEOPLE, TUNING = "General", "People", "Tuning"  # (Global's groups; Brett named General, Nov 20. Its Workshop group went to Workshop Vibes with Roadmap item 64: one link, Dec 4)
PAGES = (
    ("needs", "Needs you", "/manage", "What's waiting, and what you're preparing", CAMPAIGN, AFTER, "moderate", ()),
    ("inbox", "Inbox", "/manage/inbox", "Suggestions from the table and Claude's drafts, waiting for your OK", CAMPAIGN, AFTER, "moderate", ()),
    ("sessions", "Sessions", "/manage/sessions", "Draft, review and publish recaps; the campaign doc", CAMPAIGN, AFTER, "review", ("/manage/proposals",)),
    ("dm-tools", "Items", "/dm", "The campaign's own magic items, played on Battle for whoever carries one", CAMPAIGN, NEXT, "house_rules", ()),
    ("scene-notes", "Scene notes", "/manage/scene-notes", "Your pins on each place of askdnd's table, only yours", CAMPAIGN, NEXT, "scene_notes", ()),
    ("places", "Places and maps", "/manage/places", "The places of askdnd's table and their maps", CAMPAIGN, NEXT, "run_table", ()),
    ("table", "Table", "/manage/table", "Who plays which character, roles, D&D Beyond links", CAMPAIGN, TABLE, "see_table", ()),
    ("house", "House rules", "/manage/house-rules", "Your rulings on how askdnd rolls things at this table", CAMPAIGN, TABLE, "house_rules", ()),
    ("settings", "Settings", "/manage/settings", "The campaign's name, the DM's name, its D&D Beyond id", CAMPAIGN, TABLE, "settings", ()),
    ("history", "History", "/manage/history", "This campaign's changes, with Restore", CAMPAIGN, TABLE, "review", ()),
    # (the DM guide is read, not run: it's in the account menu's Help, not Manage's list; UNLISTED)
    ("guide", "DM guide", "/manage/dm-guide", "How the campaign record works, and getting through the backlog", CAMPAIGN, TABLE, "moderate", ()),
    # (askdnd's Workshop is Workshop Vibes' since Dec 3: one link there, Brett, Dec 4: For you, Feedback, the Roadmap,
    # Development, Product areas and Documents open from it; their old addresses still forward, app/fft/host.py)
    # (listed only where askdnd knows Workshop Vibes' address: never a dead link on staging, the independent review of #626)
    ("workshop", "Workshop Vibes", "/manage/workshop", "For you, Feedback, the Roadmap, Development and Documents, for askdnd", ASKDND, GENERAL,
     lambda user: _wv_known() and is_admin(user), ()),
    ("overview", "Overview", "/manage/askdnd", "How askdnd stands: spending, backups, accounts, tools", ASKDND, GENERAL, "admin", ()),
    ("usage", "Usage", "/manage/usage", "Claude spending and balance", ASKDND, GENERAL, "admin", ()),
    ("features", "Feature use", "/manage/features", "Which features the table uses, and on which page", ASKDND, GENERAL, "admin", ()),  # (in General as Feature use: Brett's pick FE2, Nov 25)
    ("backups", "Backups", "/manage/backups", "Nightly backups, then imports", ASKDND, GENERAL, "admin", ()),
    ("books", "Rule books", "/manage/books", "The rules books askdnd reads, and uploading one", ASKDND, GENERAL, "admin", ()),
    ("accounts", "Accounts", "/manage/accounts", "Who can sign in, who's an admin, their campaigns", ASKDND, PEOPLE, "admin", ()),
    ("campaigns", "Campaigns", "/manage/campaigns", "Every campaign, and starting one", ASKDND, PEOPLE, "admin", ()),
    ("askdnd-history", "askdnd history", "/manage/history", "Changes to accounts and askdnd as a whole", ASKDND, TUNING, "admin", ()),
    ("corrections", "Tool corrections", "/manage/tool-corrections", "Fixes to how askdnd reads D&D Beyond, for every character", ASKDND, TUNING, "admin", ()),
    ("dice", "Dice tuning", "/manage/dice", "How thrown dice move and how long they stay, for everyone", ASKDND, TUNING, "admin", ()),
    # the D&D Beyond bridge (app/ddb_bridge.py): only where it may run (DDB_BRIDGE=1)
    ("bridge", "D&D Beyond bridge", "/manage/bridge", "Whether it's awake and why, and its timers", ASKDND, TUNING,
     lambda user: config.DDB_BRIDGE and is_admin(user), ()),
    # (Roadmap item 44, Brett's pick SQ1: its own page, beside the bridge)
    ("sync", "Sync", "/manage/sync", "Every read from D&D Beyond, change sent to it and recap draft, and what happened", ASKDND, TUNING, "admin", ()),
    ("design", "Design system", "/manage/design", "Every component and token, for building askdnd", ASKDND, TUNING, "admin", ()),
)
IN_MENU = ("needs", "inbox", "sessions", "dm-tools", "scene-notes", "places", "table", "house", "settings", "history",
           "workshop", "overview", "usage", "backups", "accounts", "campaigns")  # a group's rows; the rest on its line
NEEDS = {"scene-notes": "vtt_table", "places": "vtt_table"}  # (a page that comes with a feature: listed only where it's on)
UNLISTED = ("guide",)  # (a page of the list that no menu or list down the left shows: the DM guide is the account menu's)
COUNTED = ("needs", "inbox")  # with a count of what's waiting (filled in by /manage/counts as the menu opens)


def _wv_known() -> bool:
    from app.fft import host

    return bool(host.wv_url())


def may(user: dict | None, allowed) -> bool:
    """Whether this person may open a page: its rule's name asked of app/access.py, or (the bridge) its own check."""
    return allowed(user) if callable(allowed) else _allows(user, allowed)


def pages_for(user: dict | None, path: str = "") -> list[dict]:
    """The Manage pages this person can open, with the one they're on marked. `path` is the address without
    /c/<campaign> (app/campaign_paths.py takes it off); a campaign page is "here" only at a campaign's address."""
    if not user:
        return []
    in_campaign = access.path_slug.get() is not None
    base = web.base()
    out = []
    for key, label, href, about, group, section, allowed, extra in PAGES:
        if not may(user, allowed) or (key in NEEDS and not vtt.on(access.current_campaign(), NEEDS[key])):
            continue
        same = path == href or (href != "/manage" and path.startswith(href + "/")) or any(path.startswith(p) for p in extra)
        out.append({"key": key, "label": label, "href": (base if group == CAMPAIGN else "") + href, "about": about,
                    "group": group, "section": section, "menu": key in IN_MENU, "counted": key in COUNTED,
                    "listed": key not in UNLISTED,
                    "here": same and (group == CAMPAIGN) == in_campaign})
    return out


def _ago(when: datetime | None) -> str:
    if when is None:
        return "never"
    delta = datetime.now(UTC) - when
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "less than an hour ago"
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    return "yesterday" if delta.days == 1 else f"{delta.days} days ago"


STALE_CHARACTERS = timedelta(days=7)
BACKUP_DUE = timedelta(hours=30)  # nightly, with slack


def backup_status(db: Session) -> dict:
    """When the nightly backup last worked, and whether that needs attention."""
    from app.models import JobRun

    last = db.scalar(select(JobRun).where(JobRun.name == "backup").order_by(JobRun.id.desc()))
    good = db.scalar(select(JobRun).where(JobRun.name == "backup", JobRun.status == "ok").order_by(JobRun.id.desc()))
    if last is None:
        return {"text": "No backup recorded yet", "attention": True, "last": None, "good": None}
    if last.status != "ok":
        return {"text": f"Last backup failed ({_ago(last.finished_at)})", "attention": True, "last": last, "good": good}
    overdue = datetime.now(UTC) - last.finished_at > BACKUP_DUE
    nights = (datetime.now(UTC) - last.finished_at).days  # (the nights since the last good one: Brett's pick BK1, Nov 25)
    return {"text": f"No backup for {_plural(nights, 'night')}" if overdue else f"Last backup {_ago(last.finished_at)}",
            "attention": overdue, "last": last, "good": good, "missed": nights if overdue else 0}


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def needs(db: Session, user: dict) -> list[dict]:
    """What's waiting in the campaign, most important first: one line each, with where to go.
    Admins also get askdnd-wide items (backups, spending), marked `admin`."""
    from app.admin_usage import usage_summary
    from app.extraction import session_label, timeline
    from app.models import CampaignCharacter, Character, CharacterSnapshot
    from app.suggestions import waiting_count

    campaign = web.campaign(db)
    base = web.base(campaign)
    out: list[dict] = []
    if campaign and can_moderate(user):
        n = waiting_count(db)
        if n:
            out.append({"text": f"{_plural(n, 'suggestion')} or draft{'s' if n != 1 else ''} from the table",
                        "sub": "Waiting for your OK", "href": f"{base}/manage/inbox", "go": "Decide on them"})
    if campaign and is_reviewer(user):
        status = review.statuses(db, campaign.id)
        rows = [(s, status.get(s.id, "no draft")) for s in timeline(db, campaign.id)]
        ready = [s for s, st in rows if st in ("draft", "edited")]
        if ready:
            first = ready[0]
            out.append({"text": f"{session_label(first)} is ready to review" if len(ready) == 1
                        else f"{_plural(len(ready), 'session')} ready to review",
                        "sub": "Nothing reaches the table until you publish it",
                        "href": f"{base}/manage/sessions/{first.id}" if len(ready) == 1 else f"{base}/manage/sessions",
                        "go": "Review it" if len(ready) == 1 else "Review them"})
        for s in [s for s, st in rows if st == "read"]:  # (a transcript read: its questions first, then Draft the recap)
            out.append({"text": f"{session_label(s)} has Claude's questions and suggestions",
                        "sub": "Settle them, then draft the recap", "href": f"{base}/manage/sessions/{s.id}", "go": "Open it"})
        from app.admin_sessions import draft_cost, numbers_with_notes

        noted = numbers_with_notes(db, campaign.id)
        undrafted = [s for s, st in rows if st == "no draft" and s.number in noted]
        if undrafted:  # (a button that does it: Brett's pick NY1, Nov 25; the same sessions, and draft, as Sessions' red button)

            out.append({"text": f"{_plural(len(undrafted), 'session')} not drafted yet",
                        "sub": f"About ${draft_cost(db):.2f} each · publishing one drafts the next", "href": f"{base}/manage/sessions",
                        "go": "Draft the next one", "post": f"{base}/manage/sessions/draft", "ids": [undrafted[0].id]})
        snaps = db.execute(select(CharacterSnapshot.status, CharacterSnapshot.fetched_at)  # (not the sheets themselves)
                           .join(CampaignCharacter, CampaignCharacter.character_id == CharacterSnapshot.character_id)
                           .join(Character, Character.id == CharacterSnapshot.character_id)
                           .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None),
                                  Character.ddb_id.is_not(None), Character.ddb_id != "")).all()
        failed = [s for s in snaps if s.status == "error"]
        oldest = min((s.fetched_at for s in snaps if s.fetched_at), default=None)
        where = (f"{base}/manage/table", "Table") if can_see_table(user) else ("/party", "Party")
        if failed:
            out.append({"text": f"{_plural(len(failed), 'character')} couldn't refresh from D&D Beyond",
                        "sub": "askdnd shows the last good copy; check the character is Public", "href": where[0], "go": "Check them"})
        elif oldest and datetime.now(UTC) - oldest > STALE_CHARACTERS:
            out.append({"text": f"Characters last refreshed {_ago(oldest)}", "sub": "Refresh them from D&D Beyond",
                        "href": where[0], "go": "Refresh them" if where[1] == "Table" else "See them"})
    if campaign and is_dm(user, campaign.id):  # (healing given to someone, not applied yet: the DM can apply it, app/heals.py)
        from app.heals import open_heals

        for r, tgt in open_heals(db, campaign.id):
            out.append({"text": f"{tgt.name} hasn't applied {r.total} healing from {r.character.name if r.character else 'someone'}",
                        "sub": f"{r.label}: Apply to in Table rolls, for them or with them", "href": f"/characters/{tgt.id}/battle",
                        "go": f"Open {tgt.name}"})
        from app import gifts  # (Aid or a homebrew item given, not taken yet: the DM can take it for them)

        for g, tgt in gifts.open_for_dm(db, campaign.id):
            c = gifts.card(g, tgt)
            out.append({"text": f"{tgt.name} hasn't {'applied' if g.kind == gifts.AID else 'taken'} {'Aid' if g.kind == gifts.AID else g.data.get('name')} from {g.from_name or 'someone'}",
                        "sub": c["says"] or f"{c['sub']}: it waits for their player as a card, or take it for them",
                        "post": c["url"], "fields": {"back": "manage"}, "go": c["go"] + " for them", "busy": "Sending it to D&D Beyond…", "key": "gift-take", "says": c["says"]})
    if is_admin(user):
        from app.tool_corrections_pages import open_count

        n = open_count(db)
        if n:
            out.append({"text": f"{n} tool correction{'s' if n != 1 else ''} to build into askdnd", "admin": True,
                        "sub": "Each is a patch until askdnd's code is fixed", "href": "/manage/tool-corrections", "go": "Send them to Claude"})
        b = backup_status(db)
        if b["attention"]:
            last = b["good"].finished_at.astimezone(config.TABLE_TIME).strftime("%b %-d") if b.get("good") else ""
            out.append({"text": b["text"], "sub": f"The last good copy is from {last}" if last else "askdnd has no good copy yet",
                        "href": "/manage/backups", "go": "See what failed" if b["last"] is not None and b["last"].status != "ok" else "Check the backups", "admin": True})
        u = usage_summary(db)
        if u["limit_reached"]:
            out.append({"text": f"Monthly limit of ${u['limit']:.2f} reached", "sub": "Drafting is paused until next month or a higher limit",
                        "href": "/manage/usage", "go": "Raise the limit", "admin": True})
        elif u["balance"] is not None and u["balance"] < 5:
            out.append({"text": f"About ${u['balance']:.2f} of Claude credit left", "sub": "Top up on the Anthropic console, then record it",
                        "href": "/manage/usage", "go": "Record a top-up", "admin": True})
    return out


@router.get("/manage")
def needs_you(request: Request, db: Session = Depends(get_db)):
    """The campaign's Manage home: what's waiting, as one list. Admins with no campaign role land on Campaigns."""
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    pages = pages_for(user, "/manage")
    if not any(p["key"] == "needs" for p in pages):
        if pages:
            return RedirectResponse(pages[0]["href"], status_code=303)
        return web.forbidden(request, "Manage is for the DM, reviewers and admins.")
    from app import workspace

    campaign = web.campaign(db)
    return templates.TemplateResponse(request, "manage.html", {
        "items": needs(db, user), "campaign": campaign,
        "pages": [p for p in pages if p["group"] == CAMPAIGN and p["key"] != "needs" and p["listed"]],
        **(workspace.workbench(db, request, user, campaign) if campaign else {"tiles": []})})


@router.get("/manage/counts")  # under the campaign: /c/<campaign>/manage/counts
def counts(request: Request, db: Session = Depends(get_db)):
    """What's waiting, for the counts beside Needs you and Inbox (asked for when the Manage menu opens, and by Manage
    pages, so no other page waits for them)."""
    from app.suggestions import waiting_count

    user = current_user(request)
    if not user or not can_moderate(user) or web.campaign(db) is None:
        return JSONResponse({}, headers={"Cache-Control": "no-store"})
    return JSONResponse({"needs": len(needs(db, user)), "inbox": waiting_count(db)}, headers={"Cache-Control": "no-store"})


@router.get("/manage/askdnd")
def overview(request: Request, db: Session = Depends(get_db)):
    """Backstage › Global › Overview: how each admin page stands, one card each, so most days none needs opening."""
    from app import sync_page
    from app.admin_usage import usage_summary
    from app.models import Campaign, User
    from app.tool_corrections_pages import open_count

    user, stop = web.require(request, is_admin, "askdnd's admin pages are for admins.")
    if stop:
        return stop
    u = usage_summary(db)
    b = backup_status(db)
    people = [access.level(p.email) for p in db.scalars(select(User))]
    camps = list(db.scalars(select(Campaign)))
    fixes = open_count(db)
    state = {
        # (what needs you is amber, or red when something's broken, where its card sits: Brett's pick OV1 C, Nov 25): each
        # card's (words, state), its state "" when all is well, else "needs you" or "trouble" (app/states.py's keys, Dec 1)
        "usage": (f"${u['month']:.2f} of ${u['limit']:.2f} this month" if u["limit"] is not None else "No monthly limit set",
                  "trouble" if u["limit_reached"] else "" if u["limit"] is not None else "needs you"),
        "backups": (b["text"], "trouble" if b["attention"] else ""),
        "accounts": ((f"{_plural(sum(1 for p in people if p in (access.MEMBER, access.ADMIN)), 'person', 'people')}, "
                     f"{_plural(sum(1 for p in people if p == access.ADMIN), 'admin')}"), ""),
        "campaigns": (f"{_plural(len(camps), 'campaign')}" + (f", {sum(1 for c in camps if c.is_test)} test" if any(c.is_test for c in camps) else ""), ""),
        "corrections": (f"{fixes} to build into askdnd" if fixes else "Nothing to build in", "needs you" if fixes else ""),
        **_more_states(db),
        **_workshop_states(db),
        "sync": sync_page.card_state(db),  # (its needs-you line here too: Brett's pick SQ5)
    }
    if config.DDB_BRIDGE:
        from app import ddb_bridge

        a = ddb_bridge.awake(db)
        state["bridge"] = ("Awake" if a["awake"] else "Asleep", "")
        db.commit()
    cards = [p | {"state": state.get(p["key"], ("", ""))} for p in pages_for(user, "/manage/askdnd")
             if p["group"] == ASKDND and p["key"] != "overview"]
    sections: dict[str, list[dict]] = {}
    for c in cards:  # (in the menu's own sections and order, so the page and the menu are one map: Brett's pick OV1 C)
        sections.setdefault(c["section"], []).append(c)
    return templates.TemplateResponse(request, "manage_askdnd.html", {"sections": list(sections.items())})


def _more_states(db: Session) -> dict:
    """Overview's cards that said nothing about how their page stands (Brett's pick OV2 B, Nov 25: every card a state)."""
    from app import dice
    from app.models import Revision

    week = datetime.now(UTC) - timedelta(days=7)
    from app import usage as feature_use

    used = len(feature_use.families_used(feature_use.counted(db, None, week)))  # (as Feature use counts them: one rule)
    last = db.scalar(select(func.max(Revision.created_at)))
    return {
        "features": (f"{_plural(used, 'feature')} used this week", ""),
        "askdnd-history": (f"Last change {_ago(last)}" if last else "No changes yet", ""),
        "dice": ("askdnd's own timings" if dice.tuning_from(db) == dice.clean_tuning({}) else "Tuned for everyone", ""),
        "books": _books_state(db),
    }


def _workshop_states(db: Session) -> dict:
    """Overview's Workshop Vibes card (Roadmap item 64): where askdnd's Workshop is, with what's missing for askdnd to
    work with it, or what it refused."""
    from app.fft import wv

    said, state = "In Workshop Vibes", ""
    if trouble := wv.problems():  # (a variable missing: the pause can't be read, or nothing can be sent)
        said, state = said + " · " + "; ".join(trouble), "trouble"
    if refused := wv.refused(db):  # (notes and lines Workshop Vibes refused: python -m app.fft.wv requeue sends them again)
        said, state = said + f" · {_plural(refused, 'note or line', 'notes or lines')} it refused", "trouble"
    if (replies := wv.replies_refused(db)) is not None:  # (asked hourly meanwhile, not each minute: issue 344)
        try:
            since = _ago(datetime.fromisoformat(replies["since"]))
        except (KeyError, TypeError, ValueError):
            since = "a while"
        said, state = said + f" · it began refusing the replies' question {since} ({replies.get('status')}); asked again hourly", "trouble"
    return {"workshop": (said, state)}


def _books_state(db: Session) -> tuple[str, str]:
    """Rule books' card: how many books have entries here, and how many entries."""
    from app import books

    have = books.counts(db)
    loaded = [k for k in have if sum(have[k].values())]
    n = sum(sum(v.values()) for v in have.values())
    return (f"{len(loaded)} of {len(books.BOOKS)} books · {n:,} entries" if loaded else "No books loaded yet", "" if loaded else "needs you")


# ------------------------------------------------------------------ old addresses (Manage layout, 2026-10-23)


# ------------------------------------------------------------------ design system (roadmap step 9)

# Tokens shown on the component page, in the order of app.css's :root (the stylesheet is the source of truth)
COLOR_TOKENS = (
    ("Surfaces", ("--bg", "--surface", "--surface-2", "--line", "--line-strong", "--chrome")),
    ("Text", ("--text", "--text-strong", "--muted", "--faint", "--link")),
    ("Story", ("--story-bg", "--story-line", "--story-text")),
    ("Status", ("--red", "--amber", "--green", "--blue", "--violet")),
    ("Action economy", ("--k-action", "--k-bonus", "--k-reaction", "--k-other")),
    ("Conditions", tuple(f"--cond-{slug}" for slug in ("blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled",
                                                       "incapacitated", "invisible", "paralyzed", "petrified", "poisoned", "prone",
                                                       "restrained", "stunned", "unconscious", "enlarged", "flying", "water-breathing",
                                                       "concentration", "dark", "dark-edge"))),
)
TEXT_SIZES = (("--fs-xs", "12", "Labels, secondary lines, tags"), ("--fs-sm", "14", "List cells, chips, controls"),
              ("--fs-md", "16", "Body text, a row's name"), ("--fs-lg", "19", "Section headings"),
              ("--fs-xl", "26", "Character name"), ("--fs-2xl", "30", "Page title"))
SPACE = (("--sp-1", 4), ("--sp-2", 8), ("--sp-3", 12), ("--sp-4", 16), ("--sp-5", 24), ("--sp-6", 32))
CORNERS = (("--r-sm", "6px", "Small chips, inner boxes"), ("--r-md", "8px", "Buttons, inputs"),
           ("--r-lg", "12px", "Sections, cards, panels"), ("--r-pill", "999px", "Tags, chips, counts"))


@router.get("/manage/design")
def design_page(request: Request):
    """Admins: Workshop's design system, every token and every piece Backstage is built from, with the app's own markup
    (made-up content only). askdnd's own pieces are on /manage/design/askdnd (Workshop's design system, phase 6, Dec 1)."""
    return _design(request, "design.html")


@router.get("/manage/design/askdnd")
def design_askdnd_page(request: Request):
    """Admins: askdnd's design system, every piece only askdnd's own pages use (the table, Battle, the Sheet, rolls, Story),
    drawn in Table mode. The tokens and the pieces both systems use are on Workshop's page."""
    return _design(request, "design_askdnd.html")


def _design(request: Request, page: str):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not is_admin(user):
        return web.forbidden(request, "The design system page is for admins.")
    demo = {"c": {"id": 0}, "picks": {"star": {"spell:Fire Bolt"}, "fav": {"spell:Fire Bolt", "spell:Shield"}, "remind": set(),
                                       "notes": {"spell:Shield": "Save it for the big hit"}}}
    return templates.TemplateResponse(request, page, {"colors": COLOR_TOKENS, "sizes": TEXT_SIZES, "space": SPACE,
                                                      "corners": CORNERS, "sample_moments": sample_moments(),
                                                      "plain": Linker(None, {}), "timeline_sample": timeline_sample(), **demo})


def timeline_sample() -> list[dict]:
    """The one timeline's sample on the design system page (Brett's pick B, Dec 1): made-up events, two days, one fold."""
    now = datetime.now(UTC)
    ev = lambda mins, mine, who, kind, words, more=0: {"at": now - timedelta(minutes=mins), "mine": mine, "who": who, "kind": kind,
                                                      "words": words, "event": "sample", "more": more}
    rows = [ev(5, False, "Claude", "build", "Pull request 12 opened"), ev(20, False, "Claude", "build", "Pull request 12's tests passed"),
            ev(40, True, "You", "said", "Something's wrong: the name didn't change"), ev(42, False, "Claude", "change", "Moved to Building", more=2),
            ev(50, False, "Claude", "said", "Go: one line, the way the rest of askdnd does it"), ev(60 * 26, True, "You", "said", "Renaming yourself should show at once"),
            ev(60 * 27, False, "Claude", "build", "Live on askdnd.ai"), ev(60 * 28, True, "You", "change", "Closed: it works"),
            ev(60 * 29, False, "Claude", "build", "Pull request 11 merged")]  # (more than 8: its search shows)
    rows[3]["folded"] = ["Issue 311: To fix → Fixing", "Claimed: Accounts"]
    for r in rows:
        r["day"] = web.timeline_day(r["at"])
    return rows


def sample_moments() -> list[dict]:
    """Made-up key moments for the design system's Key moment sample (_moments.html), newest first."""
    from types import SimpleNamespace as N

    named = lambda *names: [N(id=0, name=n, status=N(value="published")) for n in names]
    moment = lambda i, kind, text, when, *names: {"e": N(id=-i, kind=N(value=kind), text=text, entities=named(*names)), "when": when}
    return [moment(1, "decision", "The party agreed to escort NPC 1 to the harbour before dawn.", "Session 14 · Nov 13", "NPC 1"),
            moment(2, "reveal", "Trah recognised the seal on the letter as the Guild's.", "Session 13 · Nov 6", "Trah"),
            moment(3, "theory", "Big C suspects NPC 1 knew about the ambush all along.", "Session 12 · Oct 30", "Big C", "NPC 1"),
            moment(4, "loot", "Cole found a Potion of Healing in the cellar.", "Session 7 · Sep 25", "Cole"),
            moment(5, "event", "The party first met NPC 1 at the crossroads inn.", "Session 6 · Sep 18", "NPC 1")]


@router.get("/manage/design/panel")
def design_panel(request: Request):
    """The sample side panel and modal on the component page."""
    user = current_user(request)
    if not user or not is_admin(user):
        return web.forbidden(request, "The design system page is for admins.")
    return templates.TemplateResponse(request, "_design_panel.html", {})


# ------------------------------------------------------------------ the DM guide (Brett, 2026-10-22)


def backlog(db: Session) -> dict:
    """What's waiting in the campaign record, for the DM guide's checklist (live numbers, so it shrinks as she works)."""
    from app.extraction import session_label, timeline
    from app.models import Entity, EntityKind, Proposal, Status
    from app.suggestions import waiting_count

    campaign = web.campaign(db)
    if campaign is None:
        return {}
    sessions = timeline(db, campaign.id)
    status = review.statuses(db, campaign.id)
    rows = [(s, status.get(s.id, "no draft")) for s in sessions]
    return {
        "to_draft": [s for s, st in rows if st == "no draft" and s.source == "notes"],
        "to_record": [s for s, st in rows if st == "no draft" and s.source == "transcript"],
        "to_review": [{"s": s, "label": session_label(s), "status": st} for s, st in rows if st in ("read", "draft", "edited")],
        "published": sum(1 for _, st in rows if st == "published"),
        "total": len(rows),
        "proposals": db.scalar(select(func.count()).select_from(Proposal).where(Proposal.status == "pending")) or 0,
        "suggestions": waiting_count(db),
        "hidden": db.scalar(select(func.count()).select_from(Entity).where(
            Entity.campaign_id == campaign.id, Entity.status == Status.DRAFT, Entity.kind != EntityKind.PC)) or 0,
    }


@router.get("/manage/dm-guide")
def dm_guide(request: Request, db: Session = Depends(get_db)):
    """How the campaign record works for the DM, in plain words, with the notes backlog as a live checklist."""
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not can_moderate(user):
        return web.forbidden(request, "The DM guide is for the DM, reviewers and admins.")
    campaign = web.campaign(db)
    tabs = (("pages", "Your pages"), ("recaps", "Recaps"), ("inbox", "The inbox"), ("writing", "Writing"), ("privacy", "Who sees what"))
    tab = request.query_params.get("tab", "pages")
    return templates.TemplateResponse(request, "dm_guide.html", {
        "b": backlog(db), "tabs": tabs, "tab": tab if tab in dict(tabs) else "pages",
        "on": {"sync": vtt.on(campaign, "dm_backup"), "table": vtt.on(campaign, "vtt_table")}})  # (only what's on: DG1)
