# Roadmap item 55, piece 1: the item's page, Needs you, one decision per ask

Scope version 3 (agreed by Brett, Dec 1). Mockups: `docs/mockups/roadmap-item-page-2/` (round 1, picks all A) and
`docs/mockups/roadmap-item-tabs/` (round 2, picks all A). Branch `a35-roadmap-item` (plan area 35). Careful lane: it
changes how questions are stored, so Brett tries it locally before it merges. Pieces 2 (the review and drafts) and 3
(For you one row per item, the Roadmap list, threads, mockup versions) come after, each its own pull request.

## Data (add only: tests/test_migrations_add_only.py)

- `fft_questions.item_id`: nullable, FK to `fft_items`, indexed. A question with an item is a **decision** on that
  item. `about` gains `"item"` (about_id = the item's id) for a decision asked about the item itself.
- `rules.ask(..., item_id=)`: for `about="item"` choices may be 0 to 4 (a decision can be answered in words); a
  suggested answer is a choice marked `mine`.
- A scope's open questions become decisions: `write_scope` creates one decision per question (its suggestion its one
  choice, marked mine) and withdraws the previous version's unanswered ones (superseded). `FftScope.questions` stays
  as the version's record.
- An answer: `rules.answer` as today (sent at once; piece 2 makes it a draft in a review). Picks on a decision's mockup
  answer it as today (`doc_question`), now preferring the decision with that `doc_path` on the item.
- Once, at migration: every open question about an area whose item is on the Roadmap, or about a document an item
  points to, gets that `item_id`; every unanswered open question of each item's latest unagreed scope becomes a
  decision. Nothing is deleted.

## The page (`fft_roadmap_item.html`, `roadmap_page.item`)

- Header row: title, whose turn with a count ("Yours · 2 to decide"), New chat about R<n> ↗, ⋯, one height. Under it
  the Why's headline, then one quiet line of facts: section, size, scope version and state, waiting on you since,
  Product Area.
- **Needs you** (only when something waits): each open decision (question, its mockup card with Open mockup, choices
  as buttons with Claude's suggestion marked, Something else… in words), then the scope's OK (a link to the Scope tab;
  Scope looks right / Needs changes stay at the end of the scope until piece 2's review bar).
- Tabs: Why (first), Scope, Build, Mockups, Evidence, History. Opens on Scope while a scope waits on Brett, else Why.
  - **Why**: headline and points; where it came from (`why_from` and the item's linked issues, items and pages as
    links); Decided: each answered decision on the item with what was decided, where and when.
  - **Scope**: as today minus Open questions (they're decisions now); line comments as today.
  - **Build**: next up; steps grouped Yours then Claude's in build order, done folded; each plan with lane, progress,
    pull requests (open, merged, live) and checks.
  - **Mockups**: the item's pages (`roadmap_page.pages`), each with its decision's state.
  - **Evidence**: Claude's time so far (usage), open issues in its plans, table use of the Product Areas of the
    features its issues name (`app/usage.py`, players and the DM only).
  - **History**: events newest first, grouped by day, filter chips (versions, decisions, comments, build).
- A decision's mockup opens in the large window (the one Picture/Use window family, `_window.html`), its question
  and choices at the foot.

## Checks

Tests for: a decision on an item (ask, answer in words, choice, picks), a scope's questions becoming decisions and
being superseded, the backfill, the page's Needs you and tabs, refusals and reading (tests/test_refusals.py,
tests/test_reading.py), layout widths. Help (About, FAQ), the design system, docs/MAP.md, docs/testing-guide.md.
