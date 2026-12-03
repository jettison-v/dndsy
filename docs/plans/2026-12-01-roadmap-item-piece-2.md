# Roadmap item 55, piece 2: the review and drafts

Scope version 3 (Brett's OK, Dec 1); his picks 1A and 2A on `docs/mockups/roadmap-item-page-2/`: "Send now, or
Start a review (GitHub's way)", and "an answer to a decision waits with the review, unless you choose Send now".
Builds on piece 1 (pull request 612). Branch `a35-roadmap-review` from main once 612 has merged.

## What Brett sees

- The first comment he writes on an item whose scope waits on him (a line's Comment, the whole scope's box, or Something
  else… on a decision) offers **Send now** or **Start a review**. Choosing a decision's choice offers the same.
- Once a review is started on the item, every box says **Add to review** (and keeps a small Send now): comments,
  answers to decisions (a choice or words) and picks on its mockups wait as drafts only he sees. A draft shows on its
  line ("Draft · only you see it", indented under the line with a bracket), Edit and Delete; a decision with a draft
  answer shows it as chosen, "a draft in your review".
- A bar fixed to the bottom of the page: "Your review of R<n> · 3 drafts" (2 comments and 1 answer), with **Send**,
  **Needs changes**, **Scope looks right**, and Discard. Send posts the drafts; the two verdicts post them with the verdict
  (Scope looks right and Needs changes leave the end of the scope; the scope's OK under Needs you points at the bar).
- Drafts survive a reload. Unsent drafts show on the Roadmap list's row and in For you ("2 drafts unsent"); For you's
  one-row-per-item comes in piece 3, so for now a line under the item's row.
- When no scope waits on him (building, shipped), everything sends at once as today.

## Data (add only)

- `fft_additions.held` already exists (legacy "held"): reuse it as **draft** for comments (`held=True`, sent by
  `_send_held`). Answers to decisions: a new nullable `fft_questions.draft_choice` / `draft_text` (+ `draft_at`), so a
  draft answer never counts as answered until sent. Picks on a mockup with a draft review: saved as the decision's draft.
- `rules.start_review(item)`, `rules.review_drafts(item)`, `rules.send_review(item, verdict)` (verdict: none, agree,
  changes) — sends drafts in order, then the verdict, all one transaction; `rules.discard_review`.

## Checks

Tests: drafts never reach Claude's inbox until sent; Send / Scope looks right / Needs changes each send all drafts first;
Discard drops them; a superseded decision's draft answer comes back as a warning; refusals and reading; the bar on a
phone; Help and MAP.
