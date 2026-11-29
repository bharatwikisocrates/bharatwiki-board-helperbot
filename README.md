# AIV helperbot for English Bharatpedia

Watches
[Bharatpedia:Administrator intervention against vandalism](https://en.bharatpedia.org/wiki/Bharatpedia:Administrator_intervention_against_vandalism)
and archives resolved reports. Built at Editorial Oversight's request
(25 Nov 2026).

## What it does

On every run (every 2 hours, plus a manual Run workflow button):

1. Reads the board and finds the report sections under `== New reports ==`.
2. A report is **resolved** when an admin closed it with
   `{{atop}}...{{abot}}`.
3. A resolved report is archived only after it has been closed for at
   least **24 hours** (the board's rule: a resolved report stays on the
   board for one day). Until then it stays put.
4. Archived sections are appended to the current archive page, newest at
   the bottom, and removed from the board. When the current archive passes
   100,000 bytes or 150 sections, the bot starts the next numbered archive
   and updates the board's links to it.
5. If two **open** reports name the same user or IP, the bot adds one
   short line under the newer one pointing at the older one. It never
   merges or closes a report itself.
6. The `{{Noadminbacklog}}` notice at the top of the board is kept in
   step: `|pending` while open reports exist, plain when none remain.
7. Every edit carries a clear summary naming how many reports moved and
   where they went.

## What it never does

- Never archives an open report, a report closed less than 24 hours ago,
  or a report whose closure time it cannot read (no timestamp in the
  `{{atop}}` line means it stays).
- Never blocks, reverts or warns anyone. It only moves sections.
- Never edits when the shutoff page `User:AIVHelperBot/shutoff` has any
  text on it. Blank that page to let it run again.
- A Cloudflare 403 from the GitHub runner skips the run quietly (exit 3);
  the next scheduled run retries. A real login failure fails loudly.

## Files

| File | Purpose |
| --- | --- |
| `aiv_helperbot.py` | The bot. Config at the top; `DRY_RUN = True` by default. |
| `login_check.py` | Pre-flight login check (same pattern as the archive bot). |
| `requirements.txt` | `pywikibot`, `cloudscraper`. |
| `families/bharatpedia_family.py` | pywikibot family file for en.bharatpedia.org. |
| `user-config.py` | pywikibot config (no account named; login is explicit). |
| `.github/workflows/run-bot.yml` | Schedule (every 2 hours) + manual run. |

## Deploy (one time)

1. Create a **private** GitHub repo, for example
   `bharatwiki-aiv-helperbot`, and push these files to `main`.
2. Create a bot password for the bot account at
   `Special:BotPasswords` on English Bharatpedia (grants: edit, create
   pages). A separate account such as `AIVHelperBot` is cleanest; the
   archive bot's account must not be reused.
3. In the repo, Settings -> Secrets and variables -> Actions, add:
   - `BOT_USER` — the bot account name with the bot-password suffix,
     for example `AIVHelperBot@aivhelperbot`
   - `BOT_PASS` — the bot password
4. Run it once by hand first: Actions -> Run AIV helperbot -> Run
   workflow. It runs in **dry-run mode** (`DRY_RUN = True`) and only
   prints what it would do. Check the log, then set `DRY_RUN = False`
   in `aiv_helperbot.py`, push, and run again.

## Tests

The parsing logic is tested locally, without any login or edits, in
`/tmp/test_aiv.py` (kept outside the repo): it feeds the bot the real
live board and Archive 1 texts plus a synthetic board, and checks
archiving, the 24-hour rule, duplicate notes, the backlog notice flip,
archive rotation, and the no-timestamp safety rule. All 5 cases pass.

## Board helperbot (added 29 Nov 2026)

`board_helperbot.py` widens the same idea to every board, at the
user's order: if a helper bot is set up, it should take care of all
the boards, not AIV alone. It runs every 2 hours on GitHub Actions
(`.github/workflows/run-board-bot.yml`, offset from the AIV bot) and
is in dry-run mode (`DRY_RUN = True`), nothing deployed yet.

Boards and rules:

| Board | What it archives |
| --- | --- |
| Administrators' noticeboard (AN) | Level-2 sections closed with {{atop}}...{{abot}}, once the closure is 24 hours old. Bare {{atop|status=closed}} closures (no signature inside) fall back to the section's last signature. |
| AN/Edit warring | Level-3 reports under "Active reports", closed with {{atop}}...{{abot}} or the anew-closed boilerplate, 24 hours after closure. The worked example in the collapsed table is never touched. |
| Village Pump (technical, policy, proposals, miscellaneous, idea lab, foundation) | Level-2 discussions closed with {{atop}}...{{abot}} for 24 hours, or open discussions whose last comment is 30+ days old (the Village pump archive index: "Closed and inactive discussions are moved to these archive pages"). |

Same safety pattern as the AIV bot: numbered archives with rotation
at 100,000 bytes or 150 sections, board archive links updated where
the board carries one, a shutoff page (`User:BoardHelperbot/shutoff`),
no blocks/reverts/warnings ever, and a section whose dates cannot be
read is always left alone.

Tests: `/tmp/test_boardbot.py` runs the live board texts plus
synthetic boards through the planner (AN closure forms, the AN/EW
example skip, the anew-closed fallback, Village Pump closed/inactive
rules, rotation). All checks pass. A dry plan against the live boards
on 29 Nov 2026: AN 3 of 10 sections would archive, AN/EW 0 (no real
reports), Village Pump technical 19 of 30, policy 5 of 8, proposals
10 of 14, miscellaneous 1 of 1, idea lab 2 of 2, foundation none (no
discussions yet).
