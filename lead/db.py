"""The app's memory: one SQLite file in your user folder."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY, domain TEXT UNIQUE NOT NULL, website TEXT NOT NULL, name TEXT,
    email TEXT, email_kind TEXT, score INTEGER, status TEXT NOT NULL DEFAULT 'new',
    subject TEXT, body TEXT, details TEXT NOT NULL DEFAULT '{}', error TEXT,
    priority INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sends (
    id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL, email TEXT NOT NULL, domain TEXT NOT NULL,
    subject TEXT, body TEXT, state TEXT NOT NULL, outcome TEXT, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS suppression (value TEXT PRIMARY KEY, reason TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (kind TEXT NOT NULL, cost REAL NOT NULL DEFAULT 0, at TEXT NOT NULL);
"""
# Columns added after the first release. Added to older databases on start, so nothing is ever lost.
MIGRATIONS = [
    ("leads", "notes", "TEXT"), ("leads", "source", "TEXT"),
    ("sends", "kind", "TEXT NOT NULL DEFAULT 'first'"), ("sends", "message_id", "TEXT"),
]
REPLIED = ("replied", "interested", "won", "said_no")
_queue_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today():
    return now()[:10]


@contextmanager
def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def run(sql, args=()):
    with connect() as c:
        return c.execute(sql, args).rowcount


def rows(sql, args=()):
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args)]


def one(sql, args=()):
    found = rows(sql, args)
    return found[0] if found else None


def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        for table, column, declaration in MIGRATIONS:
            if column not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def recover():
    """If the app was closed halfway through a send, never retry it blindly."""
    run("UPDATE leads SET status='unsure' WHERE status='sending'")


# --- settings ---------------------------------------------------------------

def setting(key):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else config.DEFAULTS[key]


def set_setting(key, value):
    run("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(value).strip()))


def number(key, low, high):
    try:
        value = float(setting(key))
    except ValueError:
        value = float(config.DEFAULTS[key])
    return max(low, min(value, high))


def practice():
    return setting("practice") != "0"


def daily_cap():
    return int(number("daily_cap", 0, config.HARD_CAP))


def excluded_domains():
    typed = setting("excluded_domains").replace("\n", ",").split(",")
    return {d.strip().lower().removeprefix("www.") for d in typed if d.strip()} | {"samifr.com"}


def profile():
    return setting("about_me") or (config.ROOT / "profile.md").read_text(encoding="utf-8")


# --- leads ------------------------------------------------------------------

def add_lead(domain, website, name="", priority=0, source=""):
    return run("INSERT OR IGNORE INTO leads (domain, website, name, priority, source, created) VALUES (?,?,?,?,?,?)",
               (domain, website, name, priority, source, now())) == 1


def _load(row):
    row["details"] = json.loads(row["details"])
    return row


def get(lead_id):
    row = one("SELECT * FROM leads WHERE id=?", (lead_id,))
    return _load(row) if row else None


def leads(*statuses):
    where = f"WHERE status IN ({','.join('?' * len(statuses))})" if statuses else ""
    return [_load(r) for r in rows(f"SELECT * FROM leads {where} ORDER BY score IS NULL, score DESC, id DESC",
                                   statuses)]


def count(status):
    return one("SELECT COUNT(*) n FROM leads WHERE status=?", (status,))["n"]


def waiting():
    """Everything that needs your decision on the Approvals page: new emails and follow-ups."""
    return one("SELECT COUNT(*) n FROM leads WHERE status IN ('drafted','followup')")["n"]


def update(lead_id, **fields):
    if "details" in fields:
        fields["details"] = json.dumps(fields["details"])
    cols = ", ".join(f"{k}=?" for k in fields)  # keys come from our code, never from a form
    run(f"UPDATE leads SET {cols} WHERE id=?", (*fields.values(), lead_id))


def claim(lead_id, *from_statuses):
    """Move to 'sending' only once, however many times a button is clicked."""
    marks = ",".join("?" * len(from_statuses))
    return run(f"UPDATE leads SET status='sending' WHERE id=? AND status IN ({marks})",
               (lead_id, *from_statuses)) == 1


# --- history, limits, do-not-contact ------------------------------------------

def log(kind, cost=0.0):
    run("INSERT INTO events VALUES (?,?,?)", (kind, cost, now()))


def count_today(kind):
    return one("SELECT COUNT(*) n FROM events WHERE kind=? AND at>=?", (kind, today()))["n"]


def spend_today():
    return one("SELECT COALESCE(SUM(cost),0) s FROM events WHERE at>=?", (today(),))["s"]


def sent_today():
    return one("SELECT COUNT(*) n FROM sends WHERE at>=?", (today(),))["n"]


def already_contacted(email, domain):
    return one("SELECT 1 x FROM sends WHERE lower(email)=? OR domain=?",
               ((email or "").lower(), domain)) is not None


def due_followups(days):
    """Sent more than `days` ago, nobody has replied, and we have not followed up yet."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    return rows(
        "SELECT s.id send_id, s.lead_id FROM sends s JOIN leads l ON l.id=s.lead_id "
        "WHERE s.kind='first' AND s.state='sent' AND s.outcome IS NULL AND l.status='sent' AND s.at<=? "
        "AND COALESCE(l.error,'') NOT LIKE 'Follow-up %' "
        "AND NOT EXISTS (SELECT 1 FROM sends f WHERE f.lead_id=s.lead_id AND f.kind='followup') "
        "ORDER BY s.at", (cutoff,))


def set_outcome(lead_id, outcome):
    """An answer from the company applies to the whole conversation, first email and follow-up."""
    run("UPDATE sends SET outcome=? WHERE lead_id=?", (outcome, lead_id))


# --- numbers for the dashboard ---------------------------------------------------

def funnel():
    def n(sql, args=()):
        return one(sql, args)["n"]
    emailed = "FROM sends WHERE kind='first' AND state IN ('sent','unsure')"
    marks = ",".join("?" * len(REPLIED))
    return [
        ("Found", n("SELECT COUNT(*) n FROM leads")),
        ("Checked", n("SELECT COUNT(*) n FROM leads WHERE score IS NOT NULL")),
        ("Worth emailing", n("SELECT COUNT(*) n FROM leads WHERE score>=? AND status NOT IN ('blocked','error')",
                             (number("min_score", 0, 100),))),
        ("Emailed", n(f"SELECT COUNT(*) n {emailed}")),
        ("Replied", n(f"SELECT COUNT(*) n {emailed} AND outcome IN ({marks})", REPLIED)),
        ("Interested", n(f"SELECT COUNT(*) n {emailed} AND outcome IN ('interested','won')")),
        ("Won", n(f"SELECT COUNT(*) n {emailed} AND outcome='won'")),
    ]


def by_source():
    """Which kinds of business answer? Only counts companies we have actually emailed."""
    marks = ",".join("?" * len(REPLIED))
    return rows(
        "SELECT COALESCE(NULLIF(l.source,''),'Added by hand') source, COUNT(*) sent, "
        f"COALESCE(SUM(s.outcome IN ({marks})),0) replied, "
        "COALESCE(SUM(s.outcome IN ('interested','won')),0) interested "
        "FROM sends s JOIN leads l ON l.id=s.lead_id WHERE s.kind='first' AND s.state IN ('sent','unsure') "
        "GROUP BY 1 ORDER BY interested DESC, replied DESC, sent DESC", REPLIED)


# --- searches you asked for by hand ---------------------------------------------------

def queued_searches():
    try:
        return json.loads(setting("queued_searches") or "[]")
    except ValueError:
        return []


def queue_search(sector, area):
    with _queue_lock:
        items = queued_searches()
        if len(items) >= 10:
            raise RuntimeError("You already have 10 searches waiting. Let some finish first")
        set_setting("queued_searches", json.dumps(items + [{"sector": sector, "area": area}]))


def pop_search():
    with _queue_lock:
        items = queued_searches()
        if items:
            set_setting("queued_searches", json.dumps(items[1:]))
            return items[0]


def suppress(value, reason="opted out"):
    value = value.strip().lower().removeprefix("www.")
    if value:
        run("INSERT OR REPLACE INTO suppression VALUES (?,?,?)", (value, reason, now()))


def is_suppressed(email, domain):
    email = (email or "").lower()
    values = tuple({email, domain.lower(), email.rpartition("@")[2]} - {""})
    return one(f"SELECT 1 x FROM suppression WHERE value IN ({','.join('?' * len(values))})", values) is not None
