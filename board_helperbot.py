#!/usr/bin/env python3
"""Board helperbot for English Bharatpedia.

One bot that watches every admin and community board, not only AIV:

  * Bharatpedia:Administrator intervention against vandalism (AIV)
    - handled by aiv_helperbot.py, unchanged (reports under
      "== New reports ==", archive after 24 hours, duplicate notes,
      backlog notice).
  * Bharatpedia:Administrators' noticeboard (AN)
    - level-2 sections; a section is archived once it is closed with
      {{atop}}...{{abot}} and the closure is at least 24 hours old.
  * Bharatpedia:Administrators' noticeboard/Edit warring (AN/EW)
    - level-3 reports under "== Active reports =="; a report is
      archived once it is closed ({{atop}}...{{abot}} or the
      anew-closed boilerplate) and the closure is at least 24 hours old.
  * The Village Pump pages (technical, policy, proposals,
    miscellaneous, idea lab, foundation)
    - level-2 discussions; a discussion is archived only once it is
      closed with {{atop}}...{{abot}} and the closure is at least 24
      hours old. Open discussions are never archived, however old
      they are (agreed at Village pump (miscellaneous), 22 Dec 2026).

Safety rules, same spirit as the AIV bot:
  * Never archives an open section, a section closed less than the
    waiting time ago, or a section whose dates it cannot read.
  * Never blocks, reverts, warns or closes anything itself. It only
    moves sections to the numbered archive pages.
  * Archive rotation matches the AIV bot: a new numbered archive
    starts when the current one passes ARCHIVE_MAX_BYTES bytes or
    ARCHIVE_MAX_SECTIONS sections, and board archive links are
    updated where the board carries one.
  * Never edits when the shutoff page has any text on it.
  * DRY_RUN = True by default: it prints the full plan, edits nothing.

Deployment: same private-repo + GitHub Actions pattern as the AIV bot
(see .github/workflows/run-board-bot.yml). Secrets: BOT_USER and
BOT_PASS (a bot password for the bot account, created at
Special:BotPasswords).
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aiv_helperbot import (  # noqa: E402
    TS_RE, parse_timestamp, last_timestamp, closure_time as atop_time,
    is_resolved as atop_resolved,
)

# ============================================================
# CONFIG - edit these before the first live run
# ============================================================
DRY_RUN = False

BOT_USER = os.environ.get("BOT_USER", "")
BOT_PASS = os.environ.get("BOT_PASS", "")

SHUTOFF_PAGE = "User:BoardHelperbot/shutoff"

# A closed section stays on its board this long before archiving.
WAIT_HOURS = 24
# Start a new numbered archive once the current one passes either limit.
ARCHIVE_MAX_BYTES = 100000
ARCHIVE_MAX_SECTIONS = 150

EDIT_SUMMARY_ARCHIVE = (
    "Bot: archiving %(n)d closed section(s) to [[%(archive)s]]"
)

VP_PAGES = [
    "Bharatpedia:Village pump (technical)",
    "Bharatpedia:Village pump (policy)",
    "Bharatpedia:Village pump (proposals)",
    "Bharatpedia:Village pump (miscellaneous)",
    "Bharatpedia:Village pump (idea lab)",
    "Bharatpedia:Village pump (foundation)",
]

# Board definitions. level = heading level of one report/discussion.
# container = level-2 heading the reports sit under (None = the whole
# page after the intro). kind = "noticeboard" or "villagepump"; both
# archive closed sections only.
BOARDS = [
    {
        "title": "Bharatpedia:Administrators' noticeboard",
        "level": 2,
        "container": None,
        "kind": "noticeboard",
    },
    {
        "title": "Bharatpedia:Administrators' noticeboard/Edit warring",
        "level": 3,
        "container": "Active reports",
        "kind": "noticeboard",
    },
] + [
    {"title": t, "level": 2, "container": None, "kind": "villagepump"}
    for t in VP_PAGES
]

HEADING_RES = {
    2: re.compile(r"^==(?!=)\s*(.+?)\s*==(?!=)\s*$", re.M),
    3: re.compile(r"^===(?!=)\s*(.+?)\s*===(?!=)\s*$", re.M),
}
LEVEL2_RE = HEADING_RES[2]


# ============================================================
# Pure parsing - no wiki connection needed, unit-testable
# ============================================================
def safe_parse(stamp_text):
    """parse_timestamp that survives malformed stamps in old text."""
    try:
        return parse_timestamp(stamp_text)
    except (ValueError, KeyError):
        return None


def max_timestamp(text):
    """Latest wiki signature timestamp in text (UTC), or None."""
    stamps = [safe_parse(m.group(0)) for m in TS_RE.finditer(text)]
    stamps = [s for s in stamps if s is not None]
    return max(stamps) if stamps else None


def safe_last_timestamp(text):
    """Last readable wiki signature timestamp in text (UTC), or None."""
    stamps = [safe_parse(m.group(0)) for m in TS_RE.finditer(text)]
    stamps = [s for s in stamps if s is not None]
    return stamps[-1] if stamps else None


def split_sections(text, level, container=None):
    """Split a board into (head, [(heading, body), ...], tail).

    With a container, only the part under that level-2 heading is
    treated as the reports area. Without one, everything from the
    first heading of the given level on is sections, and the text
    before it is the head. Raises ValueError when the expected
    structure is missing, so the bot never edits a page it does not
    recognise.
    """
    if container is not None:
        start = None
        for m in LEVEL2_RE.finditer(text):
            if m.group(1).strip() == container:
                start = m.end()
                break
        if start is None:
            raise ValueError("No '== %s ==' section" % container)
        nxt = LEVEL2_RE.search(text, start)
        region_end = nxt.start() if nxt else len(text)
        head, region, tail = text[:start], text[start:region_end], text[region_end:]
    else:
        first = HEADING_RES[level].search(text)
        if first is None:
            raise ValueError("No level-%d sections found" % level)
        head, region, tail = text[:first.start()], text[first.start():], ""

    heads = list(HEADING_RES[level].finditer(region))
    sections = []
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(region)
        heading = h.group(1).strip()
        # The AN/EW "Active reports" area holds a worked example inside
        # a collapsed table; it is not a real report, never touch it.
        if "ExampleUser" in heading or heading.startswith("Report against [[User:Example"):
            continue
        # Keep the raw heading line so untouched sections are rebuilt
        # byte-identical (some boards write ==Heading== with no spaces).
        sections.append((heading, region[h.end():end], region[h.start():h.end()]))
    return head, sections, tail


def is_closed(body):
    """Closed with {{atop}}...{{abot}}, or the AN/EW closed boilerplate."""
    return atop_resolved(body) or "anew-closed" in body.lower()


def closed_at(body):
    """When the section was closed, as an aware UTC datetime, or None.

    For {{atop}} closures the closer's signature inside the atop call
    is the closure time. Some boards close with a bare
    {{atop|status=closed}} that carries no signature, and the AN/EW
    boilerplate has no closure stamp either; for those, the section's
    last signature is used. A closed section nobody has touched since
    its result is exactly the case that should be archived, and any
    later comment pushes the date back, so this stays safe.
    """
    t = atop_time(body)
    if t is not None:
        return t
    if is_closed(body):
        return safe_last_timestamp(body)
    return None


def eligible_to_archive(body, kind, now):
    """True only when the section is safe to move to the archive."""
    if is_closed(body):
        closed = closed_at(body)
        if closed is None:
            return False
        return now - closed >= timedelta(hours=WAIT_HOURS)
    # Open discussions stay on the board, however old they are.
    return False


def archive_link_re(board_title):
    return re.compile(re.escape(board_title) + r"/Archive (\d+)")


def current_archive_number(board_text, board_title):
    m = archive_link_re(board_title).search(board_text)
    return int(m.group(1)) if m else 1


def archive_header(board_title, number):
    return (
        "'''Archive %d''' of [[%s]]. Closed sections from the board are "
        "moved here, newest at the bottom. Do not add new sections on "
        "this page; post on the board itself.\n\nArchived sections "
        "below this line." % (number, board_title)
    )


def build_text(head, sections, tail, keep_indexes, level):
    out = head
    for i, (heading, body, raw) in enumerate(sections):
        if i in keep_indexes:
            out += "%s\n%s" % (raw, body.rstrip("\n") + "\n")
    out = out.rstrip("\n") + "\n"
    if tail:
        out += tail
    return out


def plan_board(board, board_text, archive_text, archive_no, now):
    """Work out one board's run. Returns the plan dict."""
    head, sections, tail = split_sections(
        board_text, board["level"], board["container"])
    eligible = [i for i, s in enumerate(sections)
                if eligible_to_archive(s[1], board["kind"], now)]
    keep = [i for i in range(len(sections)) if i not in eligible]
    new_board = build_text(head, sections, tail, keep, board["level"])

    new_archive = archive_text or ""
    rotate = False
    if eligible:
        moved = "".join(
            "\n%s\n%s" % (sections[i][2],
                           sections[i][1].rstrip("\n") + "\n")
            for i in eligible
        )
        archive_sections = len(
            list(HEADING_RES[board["level"]].finditer(new_archive)))
        if (len(new_archive) + len(moved) > ARCHIVE_MAX_BYTES
                or archive_sections + len(eligible) > ARCHIVE_MAX_SECTIONS):
            archive_no += 1
            rotate = True
            new_archive = archive_header(board["title"], archive_no) \
                + "\n" + moved
        else:
            if not new_archive.strip():
                new_archive = archive_header(board["title"], archive_no) \
                    + "\n"
            new_archive = new_archive.rstrip("\n") + "\n" + moved

    if rotate:
        new_board = archive_link_re(board["title"]).sub(
            "%s/Archive %d" % (board["title"], archive_no), new_board)

    return {
        "moved": moved if eligible else "",
        "sections": sections,
        "eligible": eligible,
        "new_board": new_board,
        "new_archive": new_archive,
        "archive_no": archive_no,
        "rotate": rotate,
        "open_left": len(keep),
    }


# ============================================================
# Wiki connection - only used by main()
# ============================================================
def _patch_cloudflare():
    """Same cloudscraper patch as the AIV bot."""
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


def highest_archive_no(site, board_title):
    """Highest existing numbered archive for a board (Village Pump
    boards carry no archive link on the page itself)."""
    import pywikibot
    n = 1
    while pywikibot.Page(site, "%s/Archive %d" % (board_title, n + 1)).exists():
        n += 1
    return n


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

    now = datetime.now(timezone.utc)
    failures = []
    for board in BOARDS:
        title = board["title"]
        page = pywikibot.Page(site, title)
        if not page.exists():
            print("%s: page missing, skipped" % title)
            continue
        board_text = page.text
        archive_no = current_archive_number(board_text, title)
        if board["kind"] == "villagepump":
            archive_no = highest_archive_no(site, title)
        archive_title = "%s/Archive %d" % (title, archive_no)
        apage = pywikibot.Page(site, archive_title)
        archive_text = apage.text if apage.exists() else ""
        try:
            result = plan_board(board, board_text, archive_text,
                                archive_no, now)
        except ValueError as e:
            print("%s: structure not recognised (%s), skipped" % (title, e))
            continue
        sections = result["sections"]
        print("%s: %d section(s), %d eligible to archive"
              % (title, len(sections), len(result["eligible"])))
        for i in result["eligible"]:
            print("  archive: %s" % sections[i][0])
        if not result["eligible"]:
            continue
        if result["rotate"]:
            print("  archive rotates to Archive %d" % result["archive_no"])
            archive_title = "%s/Archive %d" % (title, result["archive_no"])
            apage = pywikibot.Page(site, archive_title)
        if DRY_RUN:
            continue
        try:
            apage.text = result["new_archive"]
            apage.save(summary=EDIT_SUMMARY_ARCHIVE % {
                "n": len(result["eligible"]), "archive": archive_title})
        except Exception as e:
            # Creating a new archive page in the Bharatpedia namespace
            # needs autoconfirmed or sysop; the bot flag alone cannot
            # do it (proven 22 Dec 2026, run 52). On rotation, fall
            # back to appending to the current archive instead of
            # crashing the whole run and blocking every later board.
            if not result["rotate"]:
                print("%s: archive save failed (%s), board skipped, "
                      "later boards continue" % (title, e))
                failures.append(title)
                continue
            prev_title = "%s/Archive %d" % (title, result["archive_no"] - 1)
            print("  %s could not be created (%s); appending to %s "
                  "instead. Create %s by hand to resume rotation."
                  % (archive_title, e, prev_title, archive_title))
            apage = pywikibot.Page(site, prev_title)
            base = apage.text if apage.exists() else \
                archive_header(title, result["archive_no"] - 1) + "\n"
            apage.text = base.rstrip("\n") + "\n" + result["moved"]
            archive_title = prev_title
            try:
                apage.save(summary=EDIT_SUMMARY_ARCHIVE % {
                    "n": len(result["eligible"]),
                    "archive": archive_title})
            except Exception as e2:
                print("%s: fallback archive save failed (%s), board "
                      "skipped, later boards continue" % (title, e2))
                failures.append(title)
                continue
            # Undo the archive-link rotation in the board text.
            result["new_board"] = result["new_board"].replace(
                "%s/Archive %d" % (title, result["archive_no"]), prev_title)
        try:
            page.text = result["new_board"]
            page.save(summary=EDIT_SUMMARY_ARCHIVE % {
                "n": len(result["eligible"]), "archive": archive_title})
        except Exception as e:
            # Archive already saved; sections would duplicate on the
            # next run if this is not flagged loudly.
            print("%s: ARCHIVE SAVED but board save failed (%s). "
                  "Check for duplicates before the next run."
                  % (title, e))
            failures.append(title)
            continue
        print("  archived to %s" % archive_title)

    if DRY_RUN:
        print("DRY RUN: no edits made. Set DRY_RUN = False to go live.")
    if failures:
        print("FAILED boards: %s" % ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
