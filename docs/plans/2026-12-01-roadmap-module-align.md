# Roadmap item 55: the build aligned to The Roadmap Module mockup

Brett, Dec 1: "we are ready to use this mockup to adjust what has been built so far". The mockup
(`docs/mockups/roadmap-module/index.html`, https://claude.ai/artifact/DpZG2yTLeF9Wg7h4Z65LVu, v2) is the spec; its
notes list his 10 comments and what each changed. Built on pull request 613's branch (`a35-roadmap-review`).
Standing rules for it: show only what the task needs (memory show-only-what-the-task-needs); each comment folded into
the whole (memory feedback-holistically); nothing asked in Workshop while the Roadmap workflow is worked out in chat.

## The item page
- Title: the ID as a small muted fixed-width tag (one `id_tag` piece, used everywhere IDs show: Roadmap, For you,
  issues, checks), the title, an i button opening Details (section, size, waiting since, came from), one whose-turn
  pill, Your review (when open), New chat, ⋯. No "Roadmap ›" crumb. Why: one line under the title, full width.
- Needs you: decisions (question in regular weight, mockup card, choices in regular weight, Claude's suggestion marked
  by a word), then the scope's OK.
- Tabs: Scope, Mockups, Evidence, Build, Activity (Why's points and Decided move to Activity / under the title).
- Scope: versions and what changed on one line; the document; comments in the margin only while one is open; earlier
  versions' comments folded at the end; Scope looks right / Needs changes… at its foot (Your review's panel while a
  review is open).
- Mockups: each linked mockup with its version, your picks and comment count; Open shows it large with comments and,
  for a decision's mockup, the question at its foot.
- Evidence: before building, the case (who asked, issues it settles, the table's use of what it touches, likely
  effort from items its size); after launch, how it performs (use, issues and notes since).
- Build: one list. Steps by whose, the next marked; the plan's pull request and checks on the step that builds it (no
  separate Plans table); Brett's steps read-only here, "yours: you mark it done in For you".
- Activity: Decided, then the one timeline: Brett's pick B on docs/mockups/timeline/ (a line with a mark for who acted, time at the right, grouped by day), same-minute events by the same person folded into one; search and filters where they help (kinds: versions, decisions, comments, build). The same timeline replaces the histories on issues, plans and checks.

## The Roadmap list
Columns: drag handle, ID, Item, Stage (every stage: Idea, Claude scopes it next, Scope: your OK, Claude writes the
next version, Scope agreed, Building, Paused, Shipped, Not doing), Who (You / Claude), Next. Waiting on me filter.
Use and Size leave the list (Evidence and Details hold them).

## For you
Decide: one row per item saying what it owes, opening the item; a Roadmap step of Brett's is marked Done from its row.
Try stays its own table.

## Text and spacing
Brett went with the recommendation, A: 14px body, 13px meta, 12px labels, 20px titles, the compact spacing (4 · 8 · 12 · 20). A Backstage type scale in the design system, every Global page at once, shown to him before and after on real pages (the mockup's switch didn't scale as he expected).

## Where it stands (for whoever picks it up)
Done on `a35-roadmap-review` (pull request 613): five tabs, ID tag, no crumb, Details behind i, Why and Decided on
Activity; Build one list (plan on its step, Brett's steps done in For you, For you's Done); Evidence before and after;
the Roadmap list's ID, Item, Stage, Who, Next; decisions in regular weight; the one timeline (`_fft_bits.html`
`timeline`, `views.timeline`) on Activity, an issue's History, a plan's Timeline, a check's tries and a lane rule's changes, and in the Design system (Brett: "the timeline should go into the design system"); Backstage at 14px with steps-of-4 spacing.
Left: the Mockups tab's version, picks and comment count per mockup; the layout tests at laptop widths and visual_compare on
the new type scale; both reviews; a local look on real data (`scripts/pull_beta.sh` from the main checkout, then
`alembic upgrade head` from the worktree; preview "web-a35" on 8006 needs its launch.json entry again); Brett's local
try (Careful); merge; deploy_check; Roadmap item 55's steps 160 and 161 ticked and its result written.
