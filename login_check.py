#!/usr/bin/env python3
"""Pre-flight check for the AIV helperbot workflow: log in as the bot and
fail loudly if that does not work. Without this, a wrong bot secret makes
pywikibot prompt for a password in the middle of the run and the run
still shows green while every save quietly fails.

Exit codes:
  0  login works
  1  login failed for a real reason (bad secret, bad config, ...)
  3  the wiki API cannot be reached from this runner right now
     (403 challenge, 429, 503, or the call itself failed), so no
     login could even be attempted

That is not a bot fault and nothing is lost by skipping: reports stay
queued and the next scheduled run retries. The workflow treats exit 3
as "skip this run quietly" instead of a failure. A login failure while
the API answers 200 is a real fault (bad secret, bad config) and still
exits 1 and fails the run loudly. Every attempt prints the exact API
status it saw, so a failing run log names the cause instead of only
showing a 10 minute failure.
"""

import subprocess
import sys
import time

ATTEMPTS = 3
WAIT_SECONDS = 300

API_URL = "https://en.bharatpedia.org/w/api.php"


def api_status():
    """HTTP status of a plain API call, or None if it could not be made."""
    try:
        import aiv_helperbot  # noqa: F401  (importing applies the patch)
        from pywikibot.comms import http as pwhttp
        r = pwhttp.session.get(
            API_URL,
            params={"action": "query", "meta": "siteinfo", "format": "json"},
            timeout=30,
        )
        return r.status_code
    except Exception as exc:
        print("API call failed before any HTTP status: %s"
              % type(exc).__name__, flush=True)
        return None


def blocked_status(status):
    """True when the runner cannot reach the API, so login is moot."""
    return status is None or status in (403, 429, 503)


def single_attempt():
    import aiv_helperbot
    import pywikibot

    try:
        pywikibot.config.max_retries = 2
        pywikibot.config.retry_wait = 10
    except Exception:
        pass

    status = api_status()
    print("API status before login: %s" % status, flush=True)
    if blocked_status(status):
        print("BLOCKED: wiki API unreachable from this runner "
              "(status %s)" % status)
        return 3

    # Debug: raw bot-password login, print exact result and reason.
    print("BOT_USER=%r BOT_PASS length=%d"
          % (aiv_helperbot.BOT_USER, len(aiv_helperbot.BOT_PASS or "")),
          flush=True)
    try:
        from pywikibot.comms import http as pwhttp
        tok = pwhttp.session.get(
            API_URL,
            params={"action": "query", "meta": "tokens", "type": "login",
                    "format": "json"},
            timeout=30).json()["query"]["tokens"]["logintoken"]
        r = pwhttp.session.post(
            API_URL,
            data={"action": "login", "lgname": aiv_helperbot.BOT_USER,
                  "lgpassword": aiv_helperbot.BOT_PASS, "lgtoken": tok,
                  "format": "json"},
            timeout=30)
        print("RAW LOGIN status=%s body=%s" % (r.status_code, r.text[:300]),
              flush=True)
    except Exception as exc:
        print("RAW LOGIN raised %s: %s" % (type(exc).__name__, exc),
              flush=True)
    try:
        site = pywikibot.Site("en", "bharatpedia")
        # APISite.login() takes no username/password arguments in
        # pywikibot 9+; the password goes through ClientLoginManager.
        from pywikibot.login import ClientLoginManager
        ClientLoginManager(password=aiv_helperbot.BOT_PASS,
                           site=site,
                           user=aiv_helperbot.BOT_USER).login_to_site()
        user = site.user()
    except BaseException as exc:
        status = api_status()
        print("Login raised %s; API status after it: %s"
              % (type(exc).__name__, status), flush=True)
        if blocked_status(status):
            print("BLOCKED: wiki API unreachable from this runner "
                  "(status %s)" % status)
            return 3
        raise

    if not user:
        print("LOGIN CHECK FAILED: not logged in")
        return 1
    print("LOGIN CHECK OK: logged in as %s" % user)
    return 0


def main():
    if "--attempt" in sys.argv:
        sys.exit(single_attempt())

    last_code = 1
    for attempt in range(1, ATTEMPTS + 1):
        print("Login check attempt %d of %d..." % (attempt, ATTEMPTS),
              flush=True)
        result = subprocess.run([sys.executable, __file__, "--attempt"])
        last_code = result.returncode
        if last_code == 0:
            return
        if attempt < ATTEMPTS:
            print("Attempt %d failed (exit %d). Waiting %ds before retrying..."
                  % (attempt, last_code, WAIT_SECONDS), flush=True)
            time.sleep(WAIT_SECONDS)

    if last_code == 3:
        print("LOGIN CHECK SKIPPED: wiki API unreachable from this "
              "runner; nothing was changed and the next run will retry")
        sys.exit(3)
    print("LOGIN CHECK FAILED: all attempts failed")
    sys.exit(1)


if __name__ == "__main__":
    main()
