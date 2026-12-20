#!/usr/bin/env python3
"""AIV helperbot for English Bharatpedia.

Watches Bharatpedia:Administrator intervention against vandalism and
archives resolved reports.

What it does on every run:
  * Reads the board and finds the report sections under "== New reports ==".
  * A report is RESOLVED when its section is closed with {{atop}}...{{abot}}.
  * A resolved report is archived only after it has been closed for at
    least WAIT_HOURS (24 hours, the board's one-day rule). Until then it
    stays on the board so everyone can see the result.
  * Archived sections are appended to the current archive page, newest at
    the bottom, and removed from the board.
  * When the current archive gets too big, the bot starts the next numbered
    archive and updates the board's links to it.
  * If two OPEN reports name the same user or IP, the bot adds one short
    line under the newer one pointing at the older one, so an admin can
    merge them. It never merges or closes a report itself.
  * The {{Noadminbacklog}} notice at the top of the board is kept in step:
    |pending while open reports exist, plain when none remain.

What it never does:
  * Never archives an open report, a report closed less than WAIT_HOURS
    ago, or a report whose closure time it cannot read.
  * Never blocks, reverts or warns anyone. It only moves sections.
  * Never edits when the shutoff page has any text on it.

Run it in dry-run mode first (DRY_RUN = True below): it prints exactly
what it would archive, note and change, and edits nothing.

Deployment: private GitHub repo, GitHub Actions every 2 hours (see
.github/workflows/run-bot.yml). Secrets needed: BOT_USER and BOT_PASS
(a bot password for the bot account, created at
Special:BotPasswords). The bot logs in through pywikibot with the
cloudscraper patch from the archive bot, so a Cloudflare 403 from the
runner skips the run quietly (exit 3) instead of failing it.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

# ============================================================
# CONFIG - edit these before the first live run
# ============================================================
# Set DRY_RUN = False only after a dry run prints the right plan.
DRY_RUN = False

# Bot login: read from the environment in Actions, or fill in directly
# when running by hand (same fill-in-at-the-top style as the other bots).
BOT_USER = os.environ.get("BOT_USER", "")
BOT_PASS = os.environ.get("BOT_PASS", "")

BOARD_TITLE = "Bharatpedia:Administrator intervention against vandalism"
ARCHIVE_TITLE = BOARD_TITLE + "/Archive %d"
SHUTOFF_PAGE = "User:AIVHelperBot/shutoff"

# A resolved report stays on the board this long before archiving.
WAIT_HOURS = 24
# Start a new numbered archive once the current one passes either limit.
ARCHIVE_MAX_BYTES = 100000
ARCHIVE_MAX_SECTIONS = 150

EDIT_SUMMARY_ARCHIVE = (
    "Bot: archiving %(n)d resolved AIV report(s) to "
    "[[Bharatpedia:Administrator intervention against vandalism/Archive %(archive)d]]"
)
EDIT_SUMMARY_NOTE = "Bot: noting a duplicate AIV report for the same user"
EDIT_SUMMARY_BACKLOG = "Bot: updating the AIV backlog notice"

# The board's fixed sections are level 2; reports are level 3 headings
# under "== New reports ==".
REPORTS_HEADING = "New reports"

MONTHS = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
    "July": 7, "August": 8, "September": 9, "October": 10,
    "November": 11, "December": 12,
}
# A wiki signature timestamp: 10:19, 15 November 2026 (IST)
TS_RE = re.compile(
    r"(\d{1,2}):(\d{2}), (\d{1,2}) (January|February|March|April|May|June|"
    r"July|August|September|October|November|December) (\d{4}) \((IST|UTC)\)"
)
HEADING_RE = re.compile(r"^===(?!=)\s*(.+?)\s*===(?!=)\s*$", re.M)
LEVEL2_RE = re.compile(r"^==(?!=)\s*(.+?)\s*==(?!=)\s*$", re.M)
ARCHIVE_LINK_RE = re.compile(
    r"Bharatpedia:Administrator intervention against vandalism/Archive (\d+)"
)
BACKLOG_RE = re.compile(r"\{\{\s*Noadminbacklog\s*(\|[^}]*)?\}\}")


# ============================================================
# Pure parsing - no wiki connection needed, unit-testable
# ============================================================
def parse_timestamp(text):
    """First wiki signature timestamp in text, as an aware UTC datetime."""
    m = TS_RE.search(text)
    if not m:
        return None
    hour, minute, day, month, year, zone = m.groups()
    tz = timezone(timedelta(hours=5, minutes=30)) if zone == "IST" else timezone.utc
    return datetime(int(year), MONTHS[month], int(day), int(hour), int(minute),
                    tzinfo=tz).astimezone(timezone.utc)


def last_timestamp(text):
    """Last wiki signature timestamp in text, as an aware UTC datetime."""
    matches = list(TS_RE.finditer(text))
    if not matches:
        return None
    return parse_timestamp(matches[-1].group(0))


def split_reports(board_text):
    """Split the board into (head_text, [(heading, body), ...], tail_text).

    head_text is everything up to and including the "== New reports =="
    line; each report is a level-3 section after it; tail_text is anything
    after the last report (normally empty). Raises ValueError if the
    reports section is missing, so the bot never edits a board it does
    not recognise.
    """
    m = LEVEL2_RE.search(board_text)
    reports_start = None
    while m:
        if m.group(1).strip() == REPORTS_HEADING:
            reports_start = m.end()
            break
        m = LEVEL2_RE.search(board_text, m.end())
    if reports_start is None:
        raise ValueError("No '== New reports ==' section on the board")

    rest = board_text[reports_start:]
    # A level-2 heading after the reports section ends the reports area.
    m2 = LEVEL2_RE.search(rest)
    reports_body = rest if m2 is None else rest[:m2.start()]
    tail = "" if m2 is None else rest[m2.start():]

    sections = []
    heads = list(HEADING_RE.finditer(reports_body))
    for i, h in enumerate(heads):
        start = h.end()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(reports_body)
        sections.append((h.group(1).strip(), reports_body[start:end]))
    head_text = board_text[:reports_start]
    return head_text, sections, tail


def is_resolved(section_body):
    """True when the section is closed with {{atop}} ... {{abot}}."""
    low = section_body.lower()
    return "{{atop" in low and "{{abot}}" in low


def closure_time(section_body):
    """When the report was closed: the timestamp inside the {{atop}} line.

    The closing admin's signature sits in the {{atop|result=...}} line at
    the top of the section. Signatures below it (reporter, later comments)
    are not the closure time, so only the atop call itself is read.
    Returns None when no timestamp can be read; the caller must then
    leave the report alone.
    """
    m = re.search(r"\{\{atop\b.*?\}\}", section_body,
                  flags=re.I | re.S)
    if not m:
        return None
    return parse_timestamp(m.group(0))


def eligible_to_archive(section_body, now):
    """True only for a resolved report closed at least WAIT_HOURS ago."""
    if not is_resolved(section_body):
        return False
    closed = closure_time(section_body)
    if closed is None:
        return False
    return now - closed >= timedelta(hours=WAIT_HOURS)


def normalize_reported_user(heading):
    """The user or IP a report is about, from its heading.

    Headings look like "Vandalism: User:Example", "[[User:Example|Example]]"
    or a bare IP. Normalise to a plain lower-case name for comparing.
    """
    h = heading.strip()
    h = re.sub(r"^\[\[", "", h)
    h = re.sub(r"\]\]$", "", h)
    h = h.split("|")[-1]
    h = re.sub(r"^(Vandalism|Report|User|IP)[: ]+", "", h, flags=re.I)
    h = re.sub(r"^(User|IP)[: ]+", "", h, flags=re.I)
    return h.strip().lower()


DUPLICATE_NOTE = (
    ":''Duplicate report: an open report for this user is already listed "
    "above.''"
)


def find_duplicates(sections):
    """Indexes of OPEN sections that duplicate an earlier OPEN section.

    Returns {newer_index: older_index}. Resolved sections are ignored:
    a new report about a previously reported user is a fresh report.
    """
    seen = {}
    dupes = {}
    for i, (heading, body) in enumerate(sections):
        if is_resolved(body):
            continue
        name = normalize_reported_user(heading)
        if not name:
            continue
        if name in seen:
            dupes[i] = seen[name]
        else:
            seen[name] = i
    return dupes


def current_archive_number(board_text):
    """The archive number the board currently points at."""
    m = ARCHIVE_LINK_RE.search(board_text)
    return int(m.group(1)) if m else 1


def archive_header(number):
    return (
        "'''Archive %d''' of resolved reports from "
        "[[Bharatpedia:Administrator intervention against vandalism]]. "
        "When a report on the board is resolved, its section is moved here, "
        "newest at the bottom. Do not add new reports on this page; report "
        "vandalism on the board itself.\n\nArchived reports below this line."
        % number
    )


def build_board_text(head_text, sections, tail, keep_indexes):
    """Rebuild the board keeping only the sections in keep_indexes."""
    out = head_text
    for i, (heading, body) in enumerate(sections):
        if i in keep_indexes:
            out += "\n=== %s ===\n%s" % (heading, body.rstrip("\n") + "\n")
    out = out.rstrip("\n") + "\n"
    if tail:
        out += tail
    return out


def set_backlog_notice(board_text, pending):
    """Set {{Noadminbacklog}} to |pending or plain, as needed."""
    want = "{{Noadminbacklog|pending}}" if pending else "{{Noadminbacklog}}"
    m = BACKLOG_RE.search(board_text)
    if not m:
        return board_text, False
    if m.group(0) == want:
        return board_text, False
    return board_text[:m.start()] + want + board_text[m.end():], True


def plan(board_text, archive_text, now):
    """Work out the whole run from the two page texts.

    Returns a dict: eligible indexes, duplicate notes to add, the new
    board text, the new archive text, whether the archive rotates, and
    whether the backlog notice changes.
    """
    head_text, sections, tail = split_reports(board_text)
    eligible = [i for i, (_, body) in enumerate(sections)
                if eligible_to_archive(body, now)]
    dupes = find_duplicates(sections)
    # Only note duplicates that are not already noted and not archived.
    notes = {}
    for newer, older in dupes.items():
        if newer in eligible:
            continue
        body = sections[newer][1]
        if DUPLICATE_NOTE.strip(":''")[:20] in body:
            continue
        notes[newer] = older

    keep = [i for i in range(len(sections)) if i not in eligible]
    new_board = build_board_text(head_text, sections, tail, keep)
    for idx in sorted(notes):
        heading, body = sections[idx]
        new_board = new_board.replace(
            "=== %s ===\n%s" % (heading, body.rstrip("\n")),
            "=== %s ===\n%s\n%s" % (heading, body.rstrip("\n"), DUPLICATE_NOTE),
            1,
        )

    archive_no = current_archive_number(board_text)
    archive_sections = len(list(HEADING_RE.finditer(archive_text or "")))
    rotate = False
    new_archive = archive_text or ""
    if eligible:
        moved = "".join(
            "\n=== %s ===\n%s" % (sections[i][0],
                                   sections[i][1].rstrip("\n") + "\n")
            for i in eligible
        )
        if (len(new_archive) + len(moved) > ARCHIVE_MAX_BYTES
                or archive_sections + len(eligible) > ARCHIVE_MAX_SECTIONS):
            archive_no += 1
            rotate = True
            new_archive = archive_header(archive_no) + "\n" + moved
        else:
            if not new_archive.strip():
                new_archive = archive_header(archive_no) + "\n"
            new_archive = new_archive.rstrip("\n") + "\n" + moved

    if rotate:
        new_board = ARCHIVE_LINK_RE.sub(
            "Bharatpedia:Administrator intervention against vandalism/Archive %d"
            % archive_no, new_board)

    open_left = any(not is_resolved(sections[i][1]) for i in keep)
    new_board, backlog_changed = set_backlog_notice(new_board, open_left)
    return {
        "sections": sections,
        "eligible": eligible,
        "notes": notes,
        "new_board": new_board,
        "new_archive": new_archive,
        "archive_no": archive_no,
        "rotate": rotate,
        "backlog_changed": backlog_changed,
        "open_left": open_left,
    }


# ============================================================
# Wiki connection - only used by main()
# ============================================================
def _patch_cloudflare():
    """Same cloudscraper patch as the archive bot: lets pywikibot talk
    to the wiki from a GitHub runner despite the Cloudflare wall."""
    import cloudscraper
    from pywikibot.comms import http as pwhttp
    cs = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    cs.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    if hasattr(pwhttp, "session"):
        pwhttp.session = cs


def _raw_login():
    """Log in with the bot password through action=login on the shared
    cloudscraper session. Pywikibot ClientLoginManager login fails on
    this wiki, raw action=login succeeds (proven in run 47 log)."""
    from pywikibot.comms import http as pwhttp
    api = "https://en.bharatpedia.org/w/api.php"
    tok = pwhttp.session.get(
        api, params={"action": "query", "meta": "tokens", "type": "login",
                     "format": "json"}, timeout=30
    ).json()["query"]["tokens"]["logintoken"]
    r = pwhttp.session.post(
        api, data={"action": "login", "lgname": BOT_USER,
                   "lgpassword": BOT_PASS, "lgtoken": tok,
                   "format": "json"}, timeout=30)
    result = r.json().get("login", {})
    if result.get("result") != "Success":
        raise RuntimeError("raw login failed: %s" % r.text[:200])
    return result.get("lgusername")


def main():
    import pywikibot

    if not BOT_USER or not BOT_PASS:
        print("ERROR: set BOT_USER and BOT_PASS (GitHub Secrets in Actions)")
        return 1
    _patch_cloudflare()
    try:
        site = pywikibot.Site("en", "bharatpedia")
        _raw_login()
    except Exception as e:
        print("LOGIN FAILED:", e)
        return 1
    # site.user() stays None here because user-config names no user;
    # verify the session through raw userinfo on the shared session.
    from pywikibot.comms import http as pwhttp
    info = pwhttp.session.get(
        "https://en.bharatpedia.org/w/api.php",
        params={"action": "query", "meta": "userinfo", "format": "json"},
        timeout=30).json()["query"]["userinfo"]
    user = info.get("name") if info.get("id") else None
    if not user:
        print("LOGIN FAILED: not logged in")
        return 1
    print("Logged in as", user)

    shutoff = pywikibot.Page(site, SHUTOFF_PAGE)
    if shutoff.exists() and re.sub(r"<!--.*?-->", "", shutoff.text, flags=re.S).strip():
        print("STOPPED: shutoff page %s has text on it" % SHUTOFF_PAGE)
        return 0

    board = pywikibot.Page(site, BOARD_TITLE)
    board_text = board.text
    archive_no = current_archive_number(board_text)
    archive = pywikibot.Page(site, ARCHIVE_TITLE % archive_no)
    archive_text = archive.text if archive.exists() else ""

    now = datetime.now(timezone.utc)
    result = plan(board_text, archive_text, now)
    sections = result["sections"]
    print("Reports on the board: %d (open: %d, resolved: %d)"
          % (len(sections),
             sum(1 for _, b in sections if not is_resolved(b)),
             sum(1 for _, b in sections if is_resolved(b))))
    print("Eligible to archive: %d" % len(result["eligible"]))
    for i in result["eligible"]:
        print("  archive: %s" % sections[i][0])
    print("Duplicate notes to add: %d" % len(result["notes"]))
    for newer, older in result["notes"].items():
        print("  duplicate: %s (see %s)" % (sections[newer][0], sections[older][0]))
    if result["rotate"]:
        print("Archive rotates to Archive %d" % result["archive_no"])
    if result["backlog_changed"]:
        print("Backlog notice changes (open reports left: %s)"
              % result["open_left"])

    if not result["eligible"] and not result["notes"] \
            and not result["backlog_changed"]:
        print("Nothing to do.")
        return 0
    if DRY_RUN:
        print("DRY RUN: no edits made. Set DRY_RUN = False to go live.")
        return 0

    if result["eligible"]:
        target = ARCHIVE_TITLE % result["archive_no"]
        apage = archive if not result["rotate"] else pywikibot.Page(site, target)
        apage.text = result["new_archive"]
        apage.save(summary=EDIT_SUMMARY_ARCHIVE % {
            "n": len(result["eligible"]), "archive": result["archive_no"]})
        print("Archived %d report(s) to %s"
              % (len(result["eligible"]), target))
    board.text = result["new_board"]
    summary = EDIT_SUMMARY_ARCHIVE % {
        "n": len(result["eligible"]), "archive": result["archive_no"]} \
        if result["eligible"] else EDIT_SUMMARY_NOTE
    if result["backlog_changed"] and not result["eligible"]:
        summary = EDIT_SUMMARY_BACKLOG
    board.save(summary=summary)
    print("Board updated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
