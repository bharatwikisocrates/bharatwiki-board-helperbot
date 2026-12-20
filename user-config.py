# pywikibot config for the AIV helperbot.
# Login is done explicitly in aiv_helperbot.py with the BOT_USER and
# BOT_PASS secrets, so no username or password file is named here.
mylang = 'en'
family = 'bharatpedia'
family_files['bharatpedia'] = 'families/bharatpedia_family.py'
usernames['bharatpedia']['en'] = 'BoardHelperbot'

put_throttle = 10
max_retries = 5
retry_wait = 30
minthrottle = 3
maxthrottle = 15

user_agent_format = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
