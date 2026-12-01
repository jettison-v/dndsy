"""Backstage › Accounts (admins, /manage/accounts): who can sign in to askdnd at all, who's an admin, and which
campaigns each person is in (Manage layout, 2026-10-23). Roles in a campaign are set on that campaign's Table
(app/manage_table.py)."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access, config, view_as, web
from app.auth import is_admin
from app.db import get_db
from app.models import Campaign, User
from app.templating import templates

router = APIRouter(prefix="/manage/accounts")
DENIED = "Accounts are for admins."
BACK = "/manage/accounts"


def accounts(db: Session) -> list[dict]:
    """Everyone with an account, plus emails only in the Railway lists, with their campaigns and roles."""
    rows = access.rows_from(db)
    users = {u.email.lower(): u for u in db.scalars(select(User))}
    campaigns = list(db.scalars(select(Campaign).order_by(Campaign.id)))
    out = []
    for email in set(users) | config.ALLOWED_EMAILS | config.REVIEWER_EMAILS | config.ADMIN_EMAILS:
        u = users.get(email)
        lvl = access.level(email, rows)
        stored = u.access if u else None
        out.append({
            "user": u, "email": email, "name": u.name if u and u.name != email else "", "level": lvl,
            "owner": access.is_owner(email), "from_railway": stored is None and lvl is not None,
            "removed": stored == access.REMOVED, "invited": lvl is not None, "last_seen": u.last_seen_at if u else None,
            "campaigns": [(c, r) for c in campaigns if (r := access.role(email, c.id, rows))],
        })
        p = out[-1]  # (a test account: in campaigns, every one a test campaign; Brett's pick AC1, Nov 25: a Test tag, not a symbol)
        p["test"] = bool(p["campaigns"]) and all(c.is_test for c, _ in p["campaigns"]) and p["level"] != access.ADMIN
        p["shown"] = (p["name"].lstrip("Ω🧪 ").strip() or p["name"]) if p["test"] else p["name"]  # (the symbol that marked one in its name)
    return sorted(out, key=lambda p: (p["test"], (p["shown"] or p["name"]).lower() or p["email"]))  # (test accounts last, in their own group: AU9)


@router.get("")
def page(request: Request, db: Session = Depends(get_db)):
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    everyone = accounts(db)
    return templates.TemplateResponse(request, "manage_accounts.html", {
        "people": [p for p in everyone if p["invited"]], "away": [p for p in everyone if not p["invited"]],
        "role_labels": access.ROLE_LABELS, "me": user["email"].lower(), "toast": request.session.pop("toast", None),
        "can_view": {p["email"] for p in everyone if not view_as.refusal(user["email"], p["email"])}})


def _save(db: Session, email: str, tool: str, name: str = "") -> User:
    u = db.scalar(select(User).where(User.email == email))
    if u is None:
        u = User(email=email, name=name or email)
        db.add(u)
    elif name:
        u.name = name
    u.access = tool
    db.flush()
    access.invalidate(db)
    return u


@router.get("/new")
def add_window(request: Request):
    """+ Add an account's window (_account_add.html)."""
    _, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    return templates.TemplateResponse(request, "_account_add.html", {})


@router.post("")
def add(request: Request, email: str = Form(...), name: str = Form(""), admin: str = Form(""), db: Session = Depends(get_db)):
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    email = email.strip().lower()
    if "@" not in email:
        request.session["toast"] = web.notice("Enter an email address.", "warn")
    else:
        _save(db, email, access.ADMIN if admin else access.MEMBER, " ".join(name.split())[:200])
        db.commit()
        request.session["toast"] = f"Added {email}. Add them as a Google test user too (see below), then to a campaign on its Table."
    return RedirectResponse(BACK, status_code=303)


@router.get("/rename")
def rename_window(request: Request, email: str = "", db: Session = Depends(get_db)):
    """Rename… from a person's ⋯ on Accounts (Brett's pick AC1, Nov 25: each row one line, not an open Change name)."""
    me, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    u = db.scalar(select(User).where(User.email == email.strip().lower()))
    if u is None:
        return web.not_found(request)
    # (your own name is in the menu bar too, outside what a Save redraws: renaming yourself reloads the page; issue 311)
    yours = ((me or {}).get("email") or "").lower() == u.email
    return templates.TemplateResponse(request, "_account_rename.html", {"u": u, "yours": yours})


@router.post("/name")
def rename(request: Request, email: str = Form(...), name: str = Form(""), db: Session = Depends(get_db)):
    """Someone's name in askdnd. Google's name only fills an empty one at sign-in, so this one stays."""
    _, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    new = " ".join(name.split())[:200]
    u = db.scalar(select(User).where(User.email == email.strip().lower()))
    if u is None or not new:
        request.session["toast"] = web.notice("Enter a name.", "warn")
    else:
        u.name = new
        db.commit()
        access.invalidate()  # (the menu under their picture shows it at once: issue 280)
        request.session["toast"] = f"Renamed {new}"
    return RedirectResponse(BACK, status_code=303)


@router.post("/feedback")
def feedback(request: Request, email: str = Form(...), on: str = Form(""), db: Session = Depends(get_db)):
    """Whether an account that isn't an admin can send feedback for Claude with the backslash key (Brett's test accounts, Nov 3;
    app/fft/sending.py). It only sends: Feedback stays admins'."""
    _, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    u = db.scalar(select(User).where(User.email == email.strip().lower()))
    if u is None:
        return web.switched(request, web.notice("No such account.", "warn"), BACK, ok=False)
    u.feedback = bool(on)
    db.commit()
    access.invalidate()
    return web.switched(request, f"{u.name}: {'sends' if u.feedback else 'no longer sends'} feedback", BACK)


@router.post("/update")
def update(request: Request, email: str = Form(...), admin: str = Form(""), remove: str = Form(""),
           db: Session = Depends(get_db)):
    """The Admin flag, removing someone (they can't sign in; their campaign roles stay, for coming back), or inviting
    someone back."""
    user, denied = web.require(request, is_admin, DENIED)
    if denied:
        return denied
    email = email.strip().lower()
    mine = access.is_owner(email) or email == user["email"].lower()
    tool = access.REMOVED if remove else access.ADMIN if (admin or mine) else access.MEMBER
    if access.is_owner(email) and tool != access.ADMIN:
        return web.switched(request, web.notice("Owners are set on Railway (ADMIN_EMAILS) and are always admins.", "warn"), BACK, ok=False)
    if email == user["email"].lower() and tool != access.ADMIN:
        return web.switched(request, web.notice("You can't lower your own access.", "warn"), BACK, ok=False)
    _save(db, email, tool)
    db.commit()
    said = "Removed" if tool == access.REMOVED else f"{email}: admin" if tool == access.ADMIN else f"{email}: not an admin"
    return web.switched(request, said, BACK)  # (the Admin switch, or Invite and Remove, which come back to the list)
