"""The one table of every state a Backstage page shows, and the one pill that draws it (Brett's picks AU2 on
docs/mockups/end-of-day-audit/, Nov 25, and 13A on docs/mockups/workshop-inventory/, Dec 1: the same state had a different
colour on different pages, from two pills and five vocabularies; "keep the state words short and do not have too many").

A state's key gives its one word (AU7: a short word in a pill; anything longer goes on a line beside it) and its tone,
and the tone its colour. There are seven tones, and no others:

- ask: waiting on you (amber)
- ready: under way, or a player's turn (blue); working: under way right now (blue, moving)
- passed: done, worked, on (green)
- claude: Claude's (violet)
- failed: something failed (red)
- quiet: nothing to do (grey)

Pages draw a state with `state_word(key)` (a template global), never by choosing a class or a tone by hand; `word=` only
where the word carries a name or a number the table can't hold (a player's name, "You · 3"). Keys of one kind of thing
share a prefix ("roadmap:scoping"); the plain keys are the states several things share (Failed, Done, Running). Code that
needs a kind's words reads them from here (`words("issue")`), so a word is changed in one place.

One word, one tone (Workshop's design system, phase 6, Dec 1): a word means one thing in one colour wherever it shows.
Waiting on you is said "Yours" (four keys said Yours, two Waiting on you); Building is violet, Claude's, as on the Roadmap,
a plan and the Board (Labs' Building was blue); Ready is green, as Labs' Ready and an issue's Ready to try (the Board's
column was violet); Waiting is grey, as the Board's column and Waiting its turn (the Sync page's was blue, the bridge's
amber). tests/test_design_system.py fails on a word drawn in two tones."""

from markupsafe import Markup, escape

TONES = {"ask": "amber: waiting on you", "ready": "blue: under way, or a player's turn", "working": "blue, moving: under way now",
         "passed": "green: done", "claude": "violet: Claude's", "failed": "red: something failed", "quiet": "grey: nothing to do"}

STATES: dict[str, tuple[str, str]] = {
    # states many things share
    "done": ("Done", "passed"), "failed": ("Failed", "failed"), "passed": ("Passed", "passed"), "running": ("Running", "working"),
    "ok": ("OK", "passed"), "late": ("Late", "failed"), "on": ("On", "passed"), "off": ("Off", "quiet"), "held": ("Held", "quiet"),
    "stuck": ("Stuck", "ask"), "new": ("New", "ready"), "new name": ("New name", "ready"), "yours": ("Yours", "ask"), "claudes": ("Claude's", "claude"),
    "cancelled": ("Cancelled", "quiet"), "needs you": ("Needs you", "ask"), "trouble": ("Trouble", "failed"),
    "unsaved": ("Nothing saved yet", "ask"), "no books": ("Nothing taken yet", "quiet"), "mac ready": ("On your Mac", "passed"),
    "undone": ("Undone", "quiet"), "elsewhere": ("Elsewhere", "quiet"), "not reported": ("Not reported", "quiet"),
    "none waiting": ("None waiting", "passed"),
    "workshop:moving": ("Moving", "quiet"), "workshop:moved": ("Moved", "quiet"),  # (askdnd's Workshop in Workshop Vibes: step 7)
    # what an entry is missing, or how it came (the session review, Imports, the Inbox)
    "no race": ("Race not known", "ask"), "rewritten": ("Rewritten here", "ready"), "new description": ("New description", "ask"),
    # a session's recap (Sessions, its review page, the Inbox)
    "draft": ("Draft", "ask"), "edited": ("Edited", "ready"), "published": ("Published", "passed"),
    "drafting": ("Drafting…", "working"), "no draft": ("Not drafted", "quiet"), "read": ("To draft", "ask"),
    # a proposal in a session's review
    "accepted": ("Accepted", "passed"), "rejected": ("Rejected", "quiet"), "skipped": ("Skipped", "quiet"),
    # a Labs feature (Settings)
    "building": ("Building", "claude"), "ready": ("Ready", "passed"),
    # a document (Documents)
    "waiting": ("Yours", "ask"), "current": ("Current", "passed"), "earlier": ("Earlier", "quiet"),
    # a homebrew item (Items)
    "in play": ("In play", "passed"), "offered": ("Offered", "quiet"), "unused": ("Unused", "quiet"),  # (offered: given, waiting to be taken)
    # a piece of sync work (the Sync page, app/sync_page.py)
    "queued": ("Waiting", "quiet"), "not yet": ("Not yet", "ask"),
    # the D&D Beyond bridge's health (its needs-you line; app.js keeps it current with these, from /bridge/health)
    "bridge:live": ("Working", "passed"), "bridge:wait": ("Waiting", "quiet"), "bridge:off": ("Problem", "failed"), "bridge:asleep": ("Asleep", "passed"),
    # whose turn an issue or a note is (app/fft/views.py turn_pill; a player's carries their name)
    "turn:yours": ("Yours", "ask"), "turn:claude": ("Claude's", "claude"), "turn:player": ("A player's", "ready"),
    "turn:closed": ("Closed", "quiet"),
    # an issue, and a closed one's reason (app/fft/views.py ISSUE_WORD, CLOSED_WORD)
    "issue:to_fix": ("To fix", "claude"), "issue:fixing": ("Fixing", "claude"), "issue:asks": ("Claude asks", "ask"),
    "issue:merge_ok": ("OK to merge", "ask"), "issue:ready": ("Ready to try", "passed"), "issue:closed": ("Closed", "quiet"),
    "closed:works": ("Works now", "quiet"), "closed:wont": ("Won't do", "quiet"), "closed:same": ("Same as another", "quiet"),
    "closed:cant_repro": ("Can't reproduce", "quiet"), "closed:withdrawn": ("Withdrawn", "quiet"),
    # an idea (Feedback)
    "idea:new": ("New idea", "ask"), "idea:roadmap": ("On the Roadmap", "claude"), "idea:shipped": ("Built", "quiet"),
    "idea:declined": ("Declined", "quiet"),
    # a check (app/fft/rules.py check_state; views.CHECK_WORD)
    "check:to_try": ("To try", "ask"), "check:again": ("To try again", "ask"), "check:later": ("Later", "ask"),
    "check:asks": ("Claude asks", "ask"), "check:failed": ("Failed", "failed"), "check:fixing": ("Being fixed", "claude"),
    "check:wrong": ("Being rewritten", "claude"), "check:blocked": ("Blocked", "claude"), "check:preflight": ("Claude tries it", "claude"),
    "check:deploying": ("Deploying", "claude"), "check:passed": ("Passed", "passed"), "check:retired": ("Retired", "quiet"),
    # one try of a check
    "tried:failed": ("Failed", "failed"), "tried:passed": ("Passed", "passed"), "tried:cant": ("Can't try", "quiet"),
    "tried:untried": ("To try", "ask"),
    # what a row in For you asks of Brett (app/fft/testing_page.py)
    "act:local": ("Try locally", "ask"), "act:check": ("Try", "ask"), "act:question": ("Answer", "claude"),
    "act:decision": ("Answer", "claude"), "act:merge": ("Approve", "passed"), "act:note": ("Approve", "passed"),
    "act:idea": ("Approve", "passed"), "act:ask": ("Send", "passed"), "act:scope": ("Approve", "passed"), "act:roadmap": ("Do", "quiet"),
    # a Roadmap item's stage (app/fft/roadmap_page.py)
    "roadmap:idea": ("Idea", "quiet"), "roadmap:asked": ("Scoping", "claude"), "roadmap:scoping": ("Scope: your OK", "ask"),
    "roadmap:revising": ("Scope: Claude's", "claude"), "roadmap:agreed": ("Scope agreed", "claude"),
    "roadmap:building": ("Building", "claude"), "roadmap:paused": ("Paused", "quiet"), "roadmap:shipped": ("Shipped", "passed"),
    "roadmap:not_doing": ("Not doing", "quiet"),
    # a Roadmap item's next step, by whose it is
    "step:brett": ("Next", "ask"), "step:claude": ("Next", "claude"),
    # a plan's stage on Development (app/fft/work_page.py)
    "plan:blocker": ("Blocker", "failed"), "plan:held": ("Held", "quiet"), "plan:frozen": ("Paused", "quiet"),
    "plan:round": ("In your round", "ask"), "plan:try": ("Try it", "ask"), "plan:yours": ("Yours", "ask"),
    "plan:building": ("Building", "claude"), "plan:next": ("Claude's next", "claude"), "plan:waiting": ("Waiting its turn", "quiet"),
    "plan:done": ("Done", "passed"),
    # a Board column (app/fft/work_page.py COLUMNS)
    "column:waiting": ("Waiting", "quiet"), "column:ready": ("Ready", "passed"), "column:building": ("Building", "claude"),
    "column:shipping": ("Shipping", "passed"), "column:yours": ("Yours to try", "ask"),
    # a pull request's step in Shipping (app/fft/work_page.py pull_stage)
    "pull:review": ("In review", "claude"), "pull:behind": ("Behind main", "claude"), "pull:merging": ("Merging", "claude"),
    "pull:held": ("Your try", "ask"), "pull:not_merging": ("Not merging", "ask"), "pull:conflicts": ("Conflicts", "ask"),
    "pull:red": ("Tests failed", "failed"), "pull:going_live": ("Going live", "claude"), "pull:live": ("Live", "passed"),
    # a review's run (app/fft/reviews.py)
    "run:asked": ("Waiting its turn", "quiet"), "run:starting": ("Starting", "ready"), "run:running": ("Running", "ready"),
    "run:waiting": ("Yours", "ask"), "run:done": ("Done", "passed"), "run:stopped": ("Stopped", "quiet"),
    "run:skipped": ("Skipped", "quiet"),
    # what Tidy up changed (app/fft/tidy.py)
    "tidy:retire": ("Retired", "passed"), "tidy:withdraw": ("Withdrawn", "passed"), "tidy:join": ("Joined", "passed"),
    "tidy:tick": ("Ticked", "passed"), "tidy:close": ("Close", "passed"), "tidy:move": ("Move", "passed"),
    # a handoff (Development › Handoffs)
    "handoff:missed": ("Missed", "failed"), "handoff:you": ("Yours", "ask"), "handoff:claude": ("Claude's", "claude"),
    "handoff:askdnd": ("askdnd's", "quiet"), "handoff:done": ("Done", "passed"),
    # the status bar's two pills (_fft_status.html; the status pill, a size up): Deploys, then Usage
    "deploys:available": ("After my local try", "passed"), "deploys:independent": ("When tests pass", "ready"),
    "deploys:frozen": ("Paused", "ask"),
    "usage:ok": ("Go", "ready"), "usage:near": ("Near", "ask"), "usage:wait": ("Wait", "ask"), "usage:over": ("Stop", "failed"),
    "usage:old": ("Old", "quiet"),
}


def said(key: str) -> tuple[str, str]:
    """(word, tone) for a key; an unknown key says itself, quietly."""
    return STATES.get(key, (key, "quiet"))


def word(key: str) -> str:
    return said(key)[0]


def tone(key: str) -> str:
    return said(key)[1]


def words(kind: str) -> dict[str, str]:
    """Every word of one kind of thing, by its own key: words("issue") == {"to_fix": "To fix", …}."""
    return {k.split(":", 1)[1]: w for k, (w, _) in STATES.items() if k.startswith(kind + ":")}


def state_word(key: str, word: str | None = None, attrs: str = "") -> Markup:
    """A state as its pill: its word in its tone's colour, marked by its key (never found by its words). `word` only for a
    word the table can't hold (a name, a number); `attrs` the markers a page or a test reads."""
    w, t = said(key)
    return Markup('<span class="state-word sw-{}" data-state="{}"{}>{}</span>').format(
        t, key, Markup(attrs), escape(w if word is None else word))  # noqa: S704 (attrs: the template's own markers, never a person's words)
