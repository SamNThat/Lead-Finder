"""The assistant in the background: keeps your Approvals page topped up, then waits."""
import threading
import time

import anthropic
import requests

import config
from lead import db, inbox, mailer, pipeline, scoring

wake = threading.Event()
status = {"text": "Starting"}
INBOX_EVERY = 600  # seconds between looks at your mailbox
_last_inbox = [0.0]


def say(text, wait):
    status["text"] = text
    return wait


def _lines(key, fallback):
    typed = [line.strip() for line in db.setting(key).splitlines() if line.strip()]
    return typed or list(fallback)


def next_search():
    """Two suggested types of business, then one open search, moving round the areas."""
    n = int(db.number("search_pointer", 0, 10**9))
    sectors, areas = _lines("sectors", config.SUGGESTED), _lines("areas", config.AREAS)
    if n % 3 == 2:
        sector = config.OPEN[(n // 3) % len(config.OPEN)]
    else:
        sector = sectors[(n - n // 3) % len(sectors)]
    return n, sector, areas[(n // 2) % len(areas)]


def _followup_step(lead_id):
    """Like lead_step, but a failure must not turn an email we already sent into an 'error'."""
    try:
        pipeline.draft_followup(lead_id)
    except (anthropic.APIError, requests.RequestException):
        raise
    except Exception as e:
        db.update(lead_id, error=f"Follow-up failed: {e}"[:300])


def lead_step(lead_id, work):
    """A fault with one company is noted on that company. Faults with keys or internet stop everything."""
    try:
        work(lead_id)
    except (anthropic.APIError, requests.RequestException, RuntimeError):
        raise
    except Exception as e:
        db.update(lead_id, status="error", priority=0, error=str(e)[:300])


def step():
    """Do one piece of work. Returns how many seconds to wait before the next."""
    if not db.practice() and db.sent_today() < db.daily_cap():
        queued = db.leads("queued")
        if queued:
            mailer.send(queued[-1]["id"])
            return say("Sent an email you approved earlier", 60)

    if not db.practice() and time.time() - _last_inbox[0] > INBOX_EVERY and inbox.imap_host():
        _last_inbox[0] = time.time()
        inbox.check_quietly()

    if not (db.setting("anthropic_key") and db.setting("ch_key")):
        return say("Waiting: add your two keys in Settings", 5)

    budget = db.number("budget_usd", 0, 50)
    urgent = db.rows("SELECT id FROM leads WHERE status='new' AND priority>0 ORDER BY id LIMIT 1")
    if urgent and db.spend_today() < budget:  # something you asked for by hand
        lead_step(urgent[0]["id"], pipeline.research)
        return say("Checked the company you asked about", 1)

    if db.queued_searches() and db.spend_today() < budget:  # a search you typed in on the dashboard
        job = db.pop_search()
        status["text"] = f"Searching {job['area']}: {job['sector']}"
        db.log("search")
        try:
            found = pipeline.find(job["sector"], job["area"])
        except ValueError as e:
            return say(f"Your search came back unreadable: {e}", 10)
        return say(f"Your search found {found} new companies", 1)

    if db.setting("paused") == "1":
        return say("Paused", 5)
    target = int(db.number("target_drafts", 1, 100))
    if db.waiting() >= target:
        return say(f"Waiting for you: {db.waiting()} drafts are ready", 10)
    if db.spend_today() >= budget:
        return say("Done for today: Claude budget reached", 60)

    if db.setting("follow_ups") == "1":  # a nudge to someone who has gone quiet beats a cold email to a stranger
        due = db.due_followups(int(db.number("follow_up_days", 2, 30)))
        if due:
            status["text"] = f"Writing a follow-up for {db.get(due[0]['lead_id'])['name']}"
            _followup_step(due[0]["lead_id"])
            return 1

    minimum = db.number("min_score", 0, 100)
    for lead in db.leads("researched"):
        if lead["score"] >= minimum and not scoring.blockers(lead):
            status["text"] = f"Writing an email for {lead['name']}"
            lead_step(lead["id"], pipeline.draft)
            return 1

    fresh = db.rows("SELECT id, domain FROM leads WHERE status='new' ORDER BY id LIMIT 1")
    if fresh:
        if db.count_today("research") >= db.number("research_limit", 0, 200):
            return say("Done for today: checked as many companies as you allow", 60)
        status["text"] = f"Checking {fresh[0]['domain']}"
        lead_step(fresh[0]["id"], pipeline.research)
        return 2

    if db.count_today("search") >= config.MAX_SEARCHES_PER_DAY:
        return say("Done for today: no more searches until tomorrow", 60)
    n, sector, area = next_search()
    status["text"] = f"Searching {area}: {sector}"
    db.log("search")
    db.set_setting("search_pointer", n + 1)
    region = db.setting("region")
    try:
        pipeline.find(sector, f"{area}, {region}" if region else area)
    except ValueError as e:  # an odd reply from one search is not worth stopping for
        return say(f"A search came back unreadable: {e}", 10)
    return 2


def loop():
    while True:
        try:
            delay = step()
        except Exception as e:
            delay = say(f"Problem: {str(e)[:250]} (trying again in 5 minutes, or when you save Settings)", 300)
        wake.wait(delay)
        wake.clear()


def start():
    threading.Thread(target=loop, daemon=True).start()
