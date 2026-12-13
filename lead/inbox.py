"""Reads your inbox (read-only) so the Sent page notices replies, opt-outs and bounces by itself.

It never deletes, moves or marks anything in your mailbox. A reply that sounds like "no thanks" is
treated as an opt-out straight away, because getting that wrong in the safe direction costs nothing.
"""
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime

from lead import db

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
OPT_OUT = re.compile(
    r"\b(no thanks|no thank you|not interested|unsubscribe|remove me|take me off|stop (emailing|contacting|sending)"
    r"|do not (contact|email)|don'?t (contact|email)|please stop)\b", re.I)
BOUNCE_SUBJECT = re.compile(r"undeliver|delivery status|delivery failure|returned mail|failure notice|mail delivery", re.I)
AUTO_SUBJECT = re.compile(r"^\s*(automatic reply|auto[- ]?reply|autoreply|out of office)", re.I)
QUOTE_START = re.compile(r"^(on .{5,120} wrote:|-{2,}\s*original message|from:\s.+)", re.I)
LOOKBACK_DAYS = 45
MAX_MESSAGES = 300

state = {"at": "", "error": "", "changed": 0}


def imap_host():
    typed = db.setting("imap_host").strip()
    if typed:
        return typed
    smtp = db.setting("smtp_host").strip()
    return "imap." + smtp[5:] if smtp.startswith("smtp.") else ""


def _day(when):
    return f"{when.day:02d}-{MONTHS[when.month - 1]}-{when.year}"  # IMAP wants English month names


def fetch_recent(since):
    """Return the messages in the inbox received on or after `since`."""
    host = imap_host()
    user = db.setting("smtp_user") or db.setting("from_email")
    password = db.setting("smtp_password").replace(" ", "")
    if not (host and user and password):
        raise RuntimeError("Add your email address and app password in Settings to read replies")
    found = []
    try:
        with imaplib.IMAP4_SSL(host, timeout=30) as mailbox:
            mailbox.login(user, password)
            mailbox.select("INBOX", readonly=True)
            _, data = mailbox.search(None, "SINCE", _day(since))
            for number in data[0].split()[-MAX_MESSAGES:]:
                _, parts = mailbox.fetch(number, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw and len(raw) < 400_000:
                    found.append(message_from_bytes(raw, policy=policy.default))
    except imaplib.IMAP4.error as e:
        raise RuntimeError(f"Your mailbox refused the login. Check IMAP is on and the app password is right ({e})") from e
    return found


def _text(msg):
    """All the readable text in a message, including the report inside a bounce."""
    chunks = []
    for part in msg.walk():
        kind = part.get_content_type()
        if kind.startswith("message/"):
            chunks.extend(str(m) for m in (part.get_payload() or []) if hasattr(m, "keys"))
        elif kind.startswith("text/"):
            payload = part.get_payload(decode=True)
            if payload:
                chunks.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
    return "\n".join(chunks)


def _own_words(text):
    """What they wrote, without the quoted copy of our email underneath."""
    kept = []
    for line in text.splitlines():
        if line.startswith(">"):
            continue
        if QUOTE_START.match(line.strip()):
            break
        kept.append(line)
    return "\n".join(kept)[:1500]


def _sent_at(msg):
    try:
        when = parsedate_to_datetime(str(msg.get("Date", "")))
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _mark(send, outcome):
    db.run("UPDATE sends SET outcome=? WHERE lead_id=? AND outcome IS NULL", (outcome, send["lead_id"]))
    if outcome == "said_no":
        db.suppress(send["email"], "replied no thanks")
        db.suppress(send["domain"], "replied no thanks")
    elif outcome == "bounced":
        db.suppress(send["email"], "email bounced")


def apply(messages, pending):
    """Match messages to our sent emails. Returns how many conversations changed."""
    changed = 0

    def resolve(send, outcome):
        _mark(send, outcome)
        pending[:] = [p for p in pending if p["lead_id"] != send["lead_id"]]  # first email and follow-up together

    for msg in messages:
        if not pending:
            break
        sender = parseaddr(str(msg.get("From", "")))[1].lower()
        subject = str(msg.get("Subject", ""))
        local, _, host = sender.partition("@")
        if local in ("mailer-daemon", "postmaster") or BOUNCE_SUBJECT.search(subject):
            body = _text(msg).lower()
            for send in list(pending):
                if send in pending and send["email"].lower() in body:
                    resolve(send, "bounced")
                    changed += 1
            continue
        if str(msg.get("Auto-Submitted", "no")).lower() != "no" or AUTO_SUBJECT.match(subject) \
                or str(msg.get("Precedence", "")).lower() in ("bulk", "junk", "auto_reply"):
            continue
        when = _sent_at(msg)
        for send in list(pending):
            theirs = send["domain"]
            if send not in pending or (
                    sender != send["email"].lower() and not (host == theirs or host.endswith("." + theirs))):
                continue
            if when and when < datetime.fromisoformat(send["at"]):
                continue  # something they sent before we ever emailed them
            body = _own_words(_text(msg))
            resolve(send, "said_no" if OPT_OUT.search(f"{subject}\n{body}") else "replied")
            changed += 1
    return changed


def check(fetch=None):
    """Look for replies and bounces. Raises RuntimeError with a plain-English reason on failure."""
    pending = db.rows("SELECT * FROM sends WHERE state='sent' AND outcome IS NULL AND at>=?",
                      ((datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).isoformat(timespec="seconds"),))
    if not pending:
        state.update(at=db.now(), error="", changed=0)
        return 0
    earliest = datetime.fromisoformat(min(s["at"] for s in pending)) - timedelta(days=1)
    changed = apply((fetch or fetch_recent)(earliest), pending)
    state.update(at=db.now(), error="", changed=changed)
    return changed


def check_quietly():
    """For the background worker: a mailbox problem is shown in Settings, it never stops the app."""
    try:
        return check()
    except Exception as e:
        state.update(at=db.now(), error=str(e)[:220], changed=0)
        return 0
