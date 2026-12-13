"""Builds the final email and sends it, only after you press Approve."""
import re
import smtplib
import socket
from email.message import EmailMessage
from html import escape
from email.utils import formataddr, formatdate, make_msgid

import config
from lead import db, scoring

LINK_RE = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(com|co\.uk|io|net|org|ly)\b", re.I)


# Failures where we know for certain the email never left.
NOT_SENT = (smtplib.SMTPAuthenticationError, smtplib.SMTPConnectError, smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPHeloError,
            smtplib.SMTPNotSupportedError, ConnectionRefusedError, socket.gaierror, RuntimeError)


def tidy(text):
    text = text.replace("\r\n", "\n").replace(" — ", ", ").replace("—", ", ").replace(" – ", ", ")
    return text.strip()


def draft_problems(subject, body):
    out = []
    if not subject or "\n" in subject or "\r" in subject:
        out.append("The subject must be one line")
    if not body:
        out.append("The email is empty")
    if LINK_RE.search(f"{subject}\n{body}"):
        out.append("Remove the web address. Your portfolio link is the only one, and it is added for you")
    return out


def footer():
    return (
        f"Thanks,\n{config.SIGN_OFF}\n\n--\n{config.SENDER_NAME}, AI engineer, Manchester\n"
        f"My work: {config.PORTFOLIO_URL}\n"
        "I found this address on your website. If you would rather not hear from me, "
        'reply "no thanks" and I will not email you again.'
    )


def full_text(body):
    return f"{tidy(body)}\n\n{footer()}\n"


# Colours from samifr.com. Email apps ignore web fonts and stylesheets, so everything is inline.
BRAND, INK, MUTED, SKY, FAINT = "#1d4ed8", "#0e1116", "#4b5360", "#8ec5ff", "#7b8594"
FONT = "Arial,Helvetica,sans-serif"
TAGS = ("Web apps", "Mobile apps", "AI automation")


def footer_html():
    """The signature as the recipient sees it. The plain-text footer() is sent alongside it."""
    first, _, last = config.SENDER_NAME.rpartition(" ")
    name = f'{escape(first)} <span style="color:{BRAND}">{escape(last)}</span>' if first else escape(last)
    chips = "".join(
        f'<span style="display:inline-block;background:{SKY};color:{INK};font-size:12px;font-weight:700;'
        f'padding:3px 10px;border-radius:999px;margin:0 6px 6px 0">{escape(tag)}</span>' for tag in TAGS)
    return (
        f'<p style="margin:0 0 4px;font-family:{FONT}">Thanks,<br>{escape(config.SIGN_OFF)}</p>'
        f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;margin-top:18px">'
        f'<tr><td style="border-left:3px solid {BRAND};padding:2px 0 2px 14px;font-family:{FONT}">'
        f'<div style="font-size:17px;font-weight:700;color:{INK};line-height:1.3">{name}</div>'
        f'<div style="font-size:11.5px;letter-spacing:1.2px;text-transform:uppercase;color:{BRAND};font-weight:700;margin-top:3px">AI engineer &middot; Manchester</div>'
        f'<div style="margin-top:12px">{chips}</div>'
        f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin-top:6px"><tr>'
        f'<td bgcolor="{BRAND}" style="background:{BRAND};border-radius:8px">'
        f'<a href="{escape(config.PORTFOLIO_URL)}" style="display:inline-block;padding:9px 18px;font-family:{FONT};font-size:13.5px;'
        f'font-weight:700;color:#ffffff;text-decoration:none">See my work &rarr;</a></td></tr></table>'
        f'</td></tr></table>'
        f'<p style="margin:20px 0 0;font-family:{FONT};font-size:11.5px;line-height:1.5;color:{FAINT}">'
        'I found this address on your website. If you would rather not hear from me, reply '
        '&ldquo;no thanks&rdquo; and I will not email you again.</p>')


def full_html(body):
    paragraphs = "".join(
        f'<p style="margin:0 0 14px">{"<br>".join(escape(line) for line in block.split(chr(10)))}</p>'
        for block in tidy(body).split("\n\n"))
    return (f'<div style="font-family:{FONT};font-size:15px;line-height:1.6;color:{INK}">'
            f'{paragraphs}{footer_html()}</div>')


def build(to, subject, text, in_reply_to=None, html=None):
    sender = db.setting("from_email") or "not-set@example.invalid"
    msg = EmailMessage()
    msg["From"] = formataddr((config.SENDER_NAME, sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
    msg["List-Unsubscribe"] = f"<mailto:{sender}?subject=unsubscribe>"
    if in_reply_to:  # keeps the follow-up in the same conversation in their inbox
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def deliver(msg):
    host, port = db.setting("smtp_host"), int(db.number("smtp_port", 1, 65535))
    sender = db.setting("from_email")
    user = db.setting("smtp_user") or sender
    password = db.setting("smtp_password").replace(" ", "")
    if not (host and sender and password):
        raise RuntimeError("Fill in your email address and app password in Settings first")
    cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    # Anything that goes wrong before the message is handed over means it was certainly NOT sent.
    try:
        server = cls(host, port, timeout=30)
    except (OSError, smtplib.SMTPException) as e:
        raise RuntimeError(f"Could not connect to {host}. Check your internet and the server in Settings ({e})") from e
    with server:
        try:
            if port != 465:
                server.starttls()
            server.login(user, password)
        except (OSError, smtplib.SMTPException) as e:
            hint = (" For Google this must be a 16-letter app password from myaccount.google.com/apppasswords, "
                    "not your normal password." if "google" in host or "gmail" in host else "")
            raise RuntimeError(f"{host} would not let you log in ({e}). Check the email address and "
                               f"app password in Settings.{hint}") from e
        server.send_message(msg)


def send_test():
    sender = db.setting("from_email")
    body = "Hi there,\n\nThis is a test. It works."
    deliver(build(sender, "Lead finder test", full_text(body), html=full_html(body)))


def send(lead_id):
    """Approve one draft. Returns a message for the screen, or raises RuntimeError."""
    lead = db.get(lead_id)
    was = lead["status"]
    followup = was == "followup"
    if was not in ("drafted", "queued", "followup") or not db.claim(lead_id, was):
        raise RuntimeError("This one has already been dealt with")

    def put_back(status=was):
        db.update(lead_id, status=status)

    reasons = scoring.blockers(lead, followup=followup) + draft_problems(lead["subject"] or "", lead["body"] or "")
    first = None
    if followup:
        first = db.one("SELECT * FROM sends WHERE lead_id=? AND kind='first' ORDER BY id LIMIT 1", (lead_id,))
        if not first:
            reasons.append("The first email could not be found")
        elif first["outcome"]:
            reasons.append("They have already replied or opted out")
    if reasons:
        put_back("followup" if followup else "drafted")
        raise RuntimeError("; ".join(reasons))
    text = full_text(lead["body"])
    msg = build(lead["email"], tidy(lead["subject"]), text, in_reply_to=first and first["message_id"],
                html=full_html(lead["body"]))

    if db.practice():
        config.OUTBOX.mkdir(parents=True, exist_ok=True)
        (config.OUTBOX / f"{lead_id}-{lead['domain']}{'-followup' if followup else ''}.eml").write_bytes(bytes(msg))
        put_back("followup" if followup else "practice")
        return "Practice mode: nothing was sent. " + (
            "A copy is saved in your practice-emails folder" if followup
            else "You will find it under Sent, marked as practice")

    # Reserve the slot before sending, so nobody can be emailed twice.
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        over = c.execute("SELECT COUNT(*) FROM sends WHERE at>=?", (db.today(),)).fetchone()[0] >= db.daily_cap()
        if followup:
            duplicate = c.execute("SELECT 1 FROM sends WHERE lead_id=? AND kind='followup'", (lead_id,)).fetchone()
        else:
            duplicate = c.execute("SELECT 1 FROM sends WHERE domain=? OR lower(email)=?",
                                  (lead["domain"], lead["email"].lower())).fetchone()
        slot = None
        if not over and not duplicate:
            slot = c.execute(
                "INSERT INTO sends (lead_id, email, domain, subject, body, state, at, kind, message_id) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (lead_id, lead["email"], lead["domain"], msg["Subject"], text, "sending", db.now(),
                 "followup" if followup else "first", msg["Message-ID"])).lastrowid
    if duplicate:
        put_back("sent" if followup else "skipped")
        raise RuntimeError("Already emailed")
    if over:
        if followup:  # follow-ups are never queued: they can wait for you to come back tomorrow
            put_back("followup")
            return f"Daily limit of {db.daily_cap()} reached. Send this follow-up tomorrow"
        put_back("queued")
        return f"Daily limit of {db.daily_cap()} reached. This one will send on the next day the app is open"
    try:
        deliver(msg)
    except NOT_SENT as e:
        db.run("DELETE FROM sends WHERE id=?", (slot,))
        put_back()
        raise RuntimeError(f"Not sent: {e}") from e
    except Exception as e:  # e.g. the line dropped mid-send: it may or may not have gone
        return _unsure(lead_id, slot, e)
    db.run("UPDATE sends SET state='sent' WHERE id=?", (slot,))
    db.update(lead_id, status="sent")
    return f"Sent to {lead['email']}"


def _unsure(lead_id, slot, error):
    db.run("UPDATE sends SET state='unsure' WHERE id=?", (slot,))
    db.update(lead_id, status="unsure")
    raise RuntimeError(f"Not certain it went. Check your mailbox's Sent folder: {error}")
