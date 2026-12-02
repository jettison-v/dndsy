# Workshop's design system: the build (Roadmap item 14, step 1)

Brett, Dec 1: "Lets complete 1 and 2" — 1 is this (Workshop's design system, every Backstage piece one way), 2 is
finishing Roadmap item 55 (the Roadmap module rebuilt from these pieces with his five local-try comments). The split
itself (step 3) waits for what Brett adds about the end state.

Sources: the agreed pieces are on docs/mockups/workshop-design-system/ (text roles and Facts, picks 1A–4A) and
docs/mockups/workshop-inventory/ (42 pieces, the audit's data in its inventory.json, 16 picks: Claude's on 15, a
breadcrumb above the title on sub-pages; Brett's reasons in docs/DECISIONS.md, Dec 1).

## Rules for the whole build

- **Backstage only.** Workshop's pieces change; askdnd's (players' pages, Table mode, phones below 901px where Backstage
  takes Table mode's sizes) stay as they are. A shared class is changed only under `main.manage-page` (or a Workshop
  class/macro), unless the inventory marks it a fix on both sides (Send a note's window).
- **One way for each thing** (CLAUDE.md): each fold leaves one macro or class and deletes the others, the same change.
- **Markers, not words**: every piece keeps or gets a `data-*` marker; tests read markers.
- Lands on `a35-roadmap-review` (pull request 613) with item 55's rebuild, so Brett tries the whole thing once
  (Careful lane: database change). Commits per phase; tests and visual_compare per phase.

## The decided outcomes

| Piece | One way |
|---|---|
| Text roles | page title 20/600; section heading 15/600 sentence case; fact label 13 muted sentence case; fact value 14 regular (a state is its pill); body 14; note 13 muted. `.muted`, `.hint`, `.faint` as secondary text fold into `.note` on Backstage |
| Facts | `facts(rows, layout="list"|"row")` macro: List = label column + value column, no box of its own; Row = pairs across a line, space between. Folds dl.mech (Backstage uses), .ts-where, plan_facts/.wk-facts, .rm-info-list, dl.fb-ctx, .br-now, dl.cc-goal-lines |
| Title row | `.title-row > h1` + `.title-action` + `.subtitle` (what the page is for). Sub-pages: one breadcrumb line above the title (`.crumbs`, Brett's pick 1B). IDs in titles one style. Facts never in the subtitle |
| Tabs | one tab bar that switches in place and keeps `?tab=` in the address (pick 2A); tabs that are links today become in-place, a link still opens its tab |
| Sections | page parts are headed groups on the page, a card only for something you open (3A); headings clear, spacing consistent, a divider where parts would run together (Brett's why). `rd_section` stays for a window's parts |
| Headings | one section heading (15/600) and one small group label; `.plabel`, `.rd-sec-label`, `.ov-section-h`, `.doc-comments-h`, `.rm-needs-h`, `.fft-group-name`, `.records-head`, table group rows' gold capitals fold |
| Fold | ▸ before the words, ▾ open (4A): details.fold, details.done, rd-sec-fold's Show ▾, bare details, cc-goal; show_more keeps its list form with the same marker |
| Tables | `table_box` for anything with columns; Records (`ul.records`) kept for short lists of things with buttons (5A, use and volume decide); `table.list`, bare `.dtable.fft-table` fold; `.fft-table` (no CSS) goes |
| Finished rows | one Show finished (table_box); `Show resolved`, Done folds, earlier versions follow its look |
| Menus | `more_menu` for every ⋯ and ▾ menu; one popover piece (Details i, Your review) |
| Filters | in place via the list engine (6A); Feedback's hand-built filter row becomes `filters_above` |
| Search | one search box, one icon size |
| Buttons | Primary, Secondary, Quiet, Danger; one Danger spelling; no classless variants; hover-only buttons visible on focus |
| Fields | `field()` everywhere on Backstage (label.field folds); composer textareas get a name |
| Choices | `pick_chips` for short words; one bordered row list (`.fft-opt` look) for choices with a line of meaning (7A, used by decisions too) |
| Short forms | a reply opens in place in its thread; everything else (Rename, Merge, Decline…) in the one window (8A) |
| Composer | `.composer` one look |
| Window | `window()` for every window; Send a note joins it (both sides) |
| Details | the i popover beside the title (9A), as the one popover piece |
| Confirm | a small window saying what will happen (10A); `data-confirm` (the browser's box) goes on Backstage |
| Needs you | a box holding an item's decisions (11A); `needs_line` for a single action; one amber, one red |
| Empty | `empty_state()` everywhere; one "Nothing matches." |
| Count | pill on titles and tabs, "· N" on small labels and group rows (12A); "(N)" goes |
| State | one key table (app/states.py) drawn in state_word's pill (13A); state_tag folds into it; few, short state words (Brett's why); `.ov-state`, `.tl-*` dots, hand-picked `.tag` classes fold |
| Kinds and IDs | one kind label; one ID style |
| History | the one timeline everywhere, askdnd history included, a line opening to Restore (14A); `.tl` lists fold |
| Threads | bubbles for a conversation, compact rows for comments on a line (15A); no gold caps in who-lines |
| Answering Claude | decision_form everywhere, its choices as rows, "Claude suggests" (16A) |
| Evidence | `report()` is the piece; the design page shows it |
| Cards | board card; one card for Overview and the workspace tiles; stat tiles one grid rule |
| Steps | one step row with one tick; one progress line |
| Action rows | `.row` and the window foot; gaps on the 4px scale |
| Dead code | the 28 unused rules, design-only pieces either built or removed, classless classes gone |

## Phases (each: build, tests, visual_compare, commit)

1. Done. Text roles and secondary text; Facts macro and its folds; title row and breadcrumb; section headings and parts.
2. Done. States (one key table, one pill), counts, kinds and IDs.
3. Done. Tables, finished rows, menus and popovers, filters, search, folds, tabs in place.
4. Done. Fields, choices, composer, short forms into windows, confirm windows, window() for Send a note, notices and
   needs, empty states, buttons.
5. Done. Threads, decision form everywhere, timeline for askdnd history and `.tl`, evidence, cards, steps, action rows.
6. Done. Workshop's own Design system page (Backstage › Global › Design system shows Workshop's pieces, `/manage/design`;
   askdnd's on its askdnd tab, `/manage/design/askdnd`), docs/DESIGN.md split (askdnd's, with what both share) and
   docs/DESIGN-workshop.md (Workshop's), a guard test (tests/test_design_system.py `test_backstage_draws_only_workshops_pieces`:
   seven rules, each with its reason), the dead-code tidy-up, and the near-duplicate state words settled (one word, one
   tone: `test_every_state_word_has_one_tone`).

Then step 2: item 55's module mockup redrawn from these pieces with Brett's five comments, his look, the rebuild, both
reviews, his local try.

## Found while building (for the phase that owns it)

- Phase 4 (notices): Overview's notice line and its card name the same state two ways ("Broken" above, "Trouble" on the
  Backups card); a notice's state word comes from the one state table too.
- Phase 2's report: near-duplicate states to settle with the state table: Yours vs Waiting on you; Building blue on
  Labs, violet elsewhere; Ready green on Labs, violet as a Board column; Waiting blue on Sync, grey as a column.
- Phase 3 left for phase 4: the hidden forms a menu reveals under a table (Development's Rename…, Merge into…, Move…; Deploys' Pause asks why; an issue's Rename…) and Same as…'s server search box (`input.search-input`, it asks the server as you type, so it isn't the list engine's search box).
- Phase 3 left for phase 6: askdnd's own folds (`details.done` on World entries, `.faq`) and `table.list` (Show the Math, a level plan) stay askdnd's; the help tip grew from 16px to 18px as the one round mark with a popover's i.
- Phase 4 left for phase 5: the session review's read/edit blocks (Answer, Ask…, a suggestion's, a chapter's, a key
  moment's, an award's Edit; the recap's Edit) stay in place: a drafted text edited where it's read, htmx swaps, as
  askdnd's inline edit; Brett's call if they should open in the window. Same as…'s server search box (it asks the server
  as you type) is still its own. The Design system page's `Form row` sample still shows `label.field` (askdnd's piece).
- Phase 4 left for phase 6 (askdnd's side, not Workshop's): `hx-confirm` on the table, World entries, notes and pictures
  still uses the browser's box; Your notes' revealed composer keeps `.fb-fold`; `.quiet-warn`, `.all-clear` (the
  glossary, a suggestion's answer), `.btn.small.danger` (Concentration, the Spell Book) and `.stat.needs` are askdnd's.
- Step 2 (the module rebuild): Needs you holds its decisions without boxing each question (phase 4 left a box per
  question inside the Needs box, with boxed rows inside that: three deep); version 3 of docs/mockups/roadmap-module/ is
  the target.
- Phase 5 left for step 2 (the module rebuild): the Roadmap scope's answer foot (`.rm-foot`, a part's foot with a rule
  above, the mockup's `.foot`) and `.rm-act-top` (a margin under Why and Decided, not an action row) go with the rebuild,
  which redraws both. Left for Brett: the session review's read/edit blocks stay the one in-place editor for drafted text,
  an exception to "a reply in place, everything else in the window" (8A). Left for phase 6: `.rm-unanswered` (a comment
  waiting on Claude) and the step row's Claude dot are the same violet dot drawn twice.
- Phase 6 settled: the near-duplicate states are one word, one tone (Yours; Building violet; Ready green; Waiting grey),
  and the two violet dots are one `.claude-dot`. Left for later: askdnd's own `hx-confirm` (the table, World entries,
  notes, pictures), `label.field` (an item's creature, the glossary) and `.tag` status colours on players' pages stay
  askdnd's; the tone exceptions the state test names (Next by whose, Deploys' Paused amber, Tidy up's past-tense words
  green) are Brett's call if he wants them one tone too.
