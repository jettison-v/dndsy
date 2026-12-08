# Undo a bad deploy

One page, for when something broke on askdnd.ai (Brett's picks, Nov 19: "it broke at the table").

**Why going back works.** Some deploys change the database (they add a column or a table). Database changes only add
(tests/test_migrations_add_only.py), and anything added has a default, so the version before a deploy can still run on
the database after it. Since Dec 8 (issue 351) the website's start (`scripts/migrate.py`, run by the Procfile) and the
background worker know this: when they find the database moved on by a newer version, and it has everything they need,
they start anyway and leave the database as it is. Before that, the start ran `alembic upgrade head`, which stops on a
database it doesn't recognise, so a Rollback after a deploy that changed the database never started. (If the database
is missing something the version needs, it still refuses to start, saying what's missing: that's never a way back, but
migrations on two different lines, and Claude puts the missing one back.)

## If you're on your own (Brett)

**Plan A: Rollback in Railway** (a minute or two)

1. Open [railway.app](https://railway.app) › the **askdnd** project › the **askdnd-v2** service › **Deployments**.
2. Find the deployment just below the newest one (the last one that worked).
3. Press its **⋯** › **Rollback**.
4. Watch it: it should turn **Active** within a couple of minutes. Then open [askdnd.ai](https://askdnd.ai) and check
   that the broken thing works again.
5. Send a note in askdnd saying what broke (\ on any page). Claude picks it up from there.

If it turns **Failed** or **Crashed** instead, don't try older deployments: go to plan B. (That happens only when you
roll back to a deployment older than the new start, issue 351, and the bad deploy changed the database.)

**Plan B: Revert the change on GitHub** (about 15 minutes, while the tests run)

1. Open [the merged pull requests](https://github.com/jettison-v/dndsy/pulls?q=is%3Apr+is%3Amerged) and open the newest
   one (the one that broke it).
2. At the bottom, press **Revert**. GitHub makes a new pull request that takes the change back out.
3. Edit its title: put **[table-fix]** at the start (so it goes live even while Deploys is Paused), and save.
4. Press **Create pull request**, then **Enable auto-merge** (or **Merge** once the checks are green).
5. When it's merged, askdnd.ai deploys it by itself. Check the broken thing, then send a note as in step 5 above.
   Say in it that you reverted, so Claude puts the database's change back in the code (below).

A revert takes the whole change out, including its database change's file (in `migrations/versions/`), while the
database keeps what that file added. That's fine for now: askdnd starts on it as it is. But the next change to askdnd
must put that file back exactly as it was, or the one after it can't change the database. Claude does that, and when
Claude makes the revert itself, it keeps that file in the revert from the start.

Pause deploys in Workshop Vibes if a game is close (askdnd's **Development** or **For you**, the status bar:
**Deploys › Paused**), so nothing new deploys on top. A revert titled [table-fix] still goes.

## What Claude does

1. Go back as above: Rollback (`railway redeploy` of the last good deployment works too), or a revert pull request
   with [table-fix] in its title when Rollback can't (below). A revert of a change with a migration keeps that
   migration's file (`git revert <merge> -m 1`, then `git checkout <merge> -- migrations/versions/<its file>` and commit):
   the database already ran it, and the code must keep knowing it. A revert Brett made on GitHub took it out: the next
   pull request puts it back unchanged, first.
2. Tell Workshop Vibes which commit went: `uv run python scripts/feedback.py deploy <commit> --rollback`. Its fixes go
   back to Claude, and their checks leave Brett's For you (R9).
3. Mark the incident: `uv run python scripts/feedback.py incident <the Product Area> "what broke"`. Only that Product
   Area is Careful for 30 days (its fix gets Brett's round first). Add a line to docs/DECISIONS.md.
4. Fix it at the top of the list, then check askdnd.ai (`scripts/deploy_check.py`) and tell the people who sent notes.

**After a way back the database is ahead of the code.** The running version doesn't know the database's version, so
its deploy log says "Starting without migrating" and Sentry gets an error naming the version at every start; no
migration runs on a start until a version that knows the database's runs again. So the fix keeps the bad deploy's
migration as it was (the same file and revision id) and fixes the code around it; a new migration starts from that
revision. Never edit or delete a migration the database has already run. A start that finds the database at a version
it doesn't know and missing a table or column it needs refuses (its log names what's missing): a migration on another
line, never a way back; put the missing migration back.

**When Rollback isn't safe.** A deploy whose migration takes something away (a line marked `# removal:`) or moves rows
into new tables, as Roadmap item 64's step 3 did, may leave the database in a shape the version before it can't read.
Say so on its pull request ("Way back: revert, not Rollback"), and if it breaks, revert forward (plan B).

## What not to do

- Don't undo a database change by hand, and don't run `alembic downgrade` on askdnd.ai to make a Rollback start: a
  downgrade throws away what was written into the added columns and tables since. The older code runs on the newer
  database; leave what was added alone.
- Don't push a quick fix on top of a broken deploy during a game unless Brett says so (a `[table-fix]` commit).
