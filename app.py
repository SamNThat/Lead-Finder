"""Double-click Start.bat (or run: python app.py). The app opens in your browser."""
import csv
import io
import re
import secrets
import socket
import threading
import webbrowser
from datetime import datetime

from flask import Flask, Response, abort, flash, jsonify, redirect, render_template, request, url_for
from markupsafe import Markup

import config
from lead import db, inbox, mailer, pipeline, scoring, worker

app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
FORM_TOKEN = secrets.token_hex(16)


@app.before_request
def only_me():
    # Stops other websites open in your browser from quietly pressing buttons in this app.
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method == "POST" and not secrets.compare_digest(request.form.get("token", ""), FORM_TOKEN):
        abort(403)


def summary():
    return {"state": worker.status["text"], "drafts": db.waiting(), "sent_today": db.sent_today(),
            "cap": db.daily_cap(), "spend": f"{db.spend_today():.2f}", "paused": db.setting("paused") == "1"}


@app.context_processor
def shared():
    return {"token": FORM_TOKEN, "s": summary(), "practice": db.practice()}


@app.get("/status")
def status():
    return jsonify(summary())


def back(where="approvals", **kw):
    worker.wake.set()
    return redirect(url_for(where, **kw))


def attempt(work):
    try:
        message = work()
        if message:
            flash(message)
    except RuntimeError as e:
        flash(str(e))
    except Exception as e:
        flash(f"Something went wrong: {e}")


def greeting():
    hour = datetime.now().hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


@app.get("/")
def home():
    setup = [
        ("Claude API key", bool(db.setting("anthropic_key")), "Lets the app read websites and write emails"),
        ("Companies House key", bool(db.setting("ch_key")), "Checks a company is real and safe to email"),
        ("Email address and app password", bool(db.setting("from_email") and db.setting("smtp_password")),
         "Needed to send, and to spot replies"),
        ("Practice mode switched off", not db.practice(), "Until then nothing is really sent"),
    ]
    return render_template(
        "dashboard.html", greeting=greeting(), name=config.SIGN_OFF, funnel=db.funnel(),
        setup=setup, setup_complete=all(done for _, done, _ in setup),
        top=[l for l in db.leads("researched") if l["score"] is not None][:5], sources=db.by_source(),
        queued=db.queued_searches(), region=db.setting("region"), budget=db.number("budget_usd", 0, 50),
        research_today=db.count_today("research"), research_limit=int(db.number("research_limit", 0, 200)),
        replies=db.one("SELECT COUNT(*) n FROM sends WHERE kind='first' AND outcome='replied'")["n"],
        unsure=db.count("unsure"), followups_due=len(db.due_followups(int(db.number("follow_up_days", 2, 30))))
        if db.setting("follow_ups") == "1" else 0)


@app.get("/approvals")
def approvals():
    drafts = db.leads("drafted", "followup")
    for lead in drafts:
        is_followup = lead["status"] == "followup"
        lead["problems"] = scoring.blockers(lead, followup=is_followup) + mailer.draft_problems(
            lead["subject"], lead["body"])
        lead["first"] = db.one("SELECT at, subject FROM sends WHERE lead_id=? AND kind='first' ORDER BY id LIMIT 1",
                               (lead["id"],)) if is_followup else None
    drafts.sort(key=lambda l: l["status"] != "followup")  # follow-ups first: they are warm
    return render_template("approvals.html", drafts=drafts, footer=mailer.footer(),
                           footer_html=Markup(mailer.footer_html()))  # built only from your own settings


def save_edits(lead_id):
    if "subject" in request.form:
        db.run("UPDATE leads SET subject=?, body=? WHERE id=? AND status IN ('drafted','followup')",
               (mailer.tidy(request.form["subject"]), mailer.tidy(request.form["body"]), lead_id))


@app.post("/approvals/<int:lead_id>/<any(approve,save,skip,rewrite,never):action>")
def approval_action(lead_id, action):
    lead = db.get(lead_id) or abort(404)

    def work():
        if action == "approve":
            save_edits(lead_id)  # send exactly what is on screen
            return mailer.send(lead_id)
        if action == "save":
            save_edits(lead_id)
            return "Saved"
        if lead["status"] not in ("drafted", "followup"):
            raise RuntimeError("This one has already been dealt with")
        followup = lead["status"] == "followup"
        if action == "rewrite":
            (pipeline.draft_followup if followup else pipeline.draft)(lead_id)
            return "Rewritten"
        if followup and action == "skip":
            db.update(lead_id, status="sent", error="Follow-up skipped")  # the marker stops it coming back
            return "Follow-up skipped"
        db.update(lead_id, status="skipped")
        if action == "never":
            never_contact(lead)
        return "Removed from approvals"

    attempt(work)
    return back()


def never_contact(lead):
    db.suppress(lead["domain"])
    if lead["email"]:
        db.suppress(lead["email"])


@app.get("/leads")
def leads():
    return render_template("leads.html", leads=db.leads())


@app.post("/leads/add")
def add():
    added = bad = 0
    for line in request.form.get("websites", "").splitlines():
        if line.strip():
            try:
                added += pipeline.add_website(line, priority=1)
            except ValueError:
                bad += 1
    flash(f"Added {added}. They will be checked next." + (f" {bad} were not web addresses." if bad else ""))
    return back("leads")


@app.get("/leads/<int:lead_id>")
def lead_page(lead_id):
    lead = db.get(lead_id) or abort(404)
    reasons = scoring.blockers(lead, followup=lead["status"] == "followup") if "company" in lead["details"] else []
    history = db.rows("SELECT * FROM sends WHERE lead_id=? ORDER BY id", (lead_id,))
    return render_template("lead.html", lead=lead, blockers=reasons, history=history)


@app.post("/leads/<int:lead_id>/notes")
def lead_notes(lead_id):
    db.get(lead_id) or abort(404)
    db.update(lead_id, notes=request.form.get("notes", "").replace("\r\n", "\n").strip()[:4000])
    flash("Notes saved")
    return back("lead_page", lead_id=lead_id)


@app.post("/leads/<int:lead_id>/similar")
def find_similar(lead_id):
    lead = db.get(lead_id) or abort(404)
    what = ((lead["details"].get("analysis") or {}).get("what_they_do") or "")[:140]
    name = lead["name"] or lead["domain"]
    sector = f"companies similar to {name}" + (f" ({what})" if what else "")

    def work():
        db.queue_search(sector, db.setting("region") or "UK")
        return "Looking for companies like this one. New ones will appear in Leads within a few minutes"

    attempt(work)
    return back("lead_page", lead_id=lead_id)


@app.post("/search/now")
def search_now():
    sector = " ".join(request.form.get("sector", "").split())[:120]
    area = " ".join(request.form.get("area", "").split())[:80]
    if len(sector) < 3:
        flash("Say what kind of business to look for, for example: dental practices")
        return back("home")
    area = area or db.setting("region") or "UK"
    if "," not in area and "uk" not in area.lower():
        area += ", UK"

    def work():
        db.queue_search(sector, area)
        return f"Searching for {sector} near {area}. New companies will appear in Leads within a few minutes"

    attempt(work)
    return back("home")


def csv_download(filename, header, rows):
    def safe(cell):  # stops a spreadsheet treating text from a website as a formula
        cell = "" if cell is None else str(cell)
        return "'" + cell if cell.startswith(("=", "+", "-", "@", "\t", "\r")) else cell
    out = io.StringIO()
    out.write("﻿")  # so Excel reads accents correctly
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([safe(c) for c in row] for row in rows)
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.get("/export/<any(leads,sent):what>.csv")
def export(what):
    if what == "leads":
        return csv_download("leads.csv", ["Company", "Website", "Email", "Score", "Status", "Found by", "Notes"], [
            (l["name"], l["website"], l["email"], l["score"], l["status"], l["source"], l["notes"])
            for l in db.leads()])
    return csv_download("sent.csv", ["Date", "Company", "Email", "Type", "Subject", "Outcome"], [
        (s["at"][:10], s["name"], s["email"], s["kind"], s["subject"], s["outcome"])
        for s in db.rows("SELECT s.*, l.name FROM sends s JOIN leads l ON l.id=s.lead_id ORDER BY s.id DESC")])


@app.post("/inbox/check")
def check_inbox():
    def work():
        changed = inbox.check()
        return f"Checked your inbox. {changed} conversation{'s' if changed != 1 else ''} updated" if changed \
            else "Checked your inbox. No new replies"

    attempt(work)
    return back("sent")


@app.post("/leads/<int:lead_id>/<any(research,draft,skip,never):action>")
def lead_action(lead_id, action):
    lead = db.get(lead_id) or abort(404)

    def work():
        if lead["status"] in ("sent", "sending", "unsure", "queued") and action != "never":
            raise RuntimeError("You have already approved an email to this company")
        if action == "research":
            number = request.form.get("company_number", "").strip().upper()
            if number:
                number = number.zfill(8)
                if not number.isalnum() or len(number) != 8:
                    raise RuntimeError("A company number is 8 characters")
                db.update(lead_id, details={**lead["details"], "confirmed_number": number})
            db.update(lead_id, status="new", priority=1, error=None)
            return "It will be checked next. Refresh in a minute"
        if action == "draft":
            pipeline.draft(lead_id)
            return "Draft added to Approvals"
        db.update(lead_id, status="skipped")
        if action == "never":
            never_contact(lead)
        return "Done"

    attempt(work)
    return back("lead_page", lead_id=lead_id)


@app.get("/sent")
def sent():
    history = db.rows("SELECT s.*, l.name, l.status lead_status FROM sends s JOIN leads l ON l.id=s.lead_id "
                      "ORDER BY s.id DESC")
    followed = {s["lead_id"] for s in history if s["kind"] == "followup"}
    for s in history:  # a follow-up can be written early, once, for a company that has not answered
        s["can_follow_up"] = (s["kind"] == "first" and s["state"] == "sent" and not s["outcome"]
                              and s["lead_status"] == "sent" and s["lead_id"] not in followed)
    return render_template("sent.html", history=history, queued=db.leads("queued"), stages=db.funnel()[3:],
                           practised=db.leads("practice"), unsure=db.leads("unsure"), footer=mailer.footer(),
                           inbox=inbox.state, can_read_inbox=bool(inbox.imap_host()))


@app.post("/sent/<int:send_id>/<any(interested,said_no,won):outcome>")
def outcome(send_id, outcome):
    row = db.one("SELECT * FROM sends WHERE id=?", (send_id,)) or abort(404)
    db.set_outcome(row["lead_id"], outcome)
    if outcome == "said_no":
        db.suppress(row["domain"])
        db.suppress(row["email"])
    return back("sent")


@app.post("/sent/<int:send_id>/followup")
def follow_up_now(send_id):
    row = db.one("SELECT * FROM sends WHERE id=?", (send_id,)) or abort(404)

    def work():
        pipeline.draft_followup(row["lead_id"])
        return "Follow-up written. Check it below, then approve it"

    attempt(work)
    return back("approvals")


@app.post("/sent/<int:lead_id>/<any(was_sent,not_sent):result>")
def resolve_unsure(lead_id, result):
    """You looked in your mailbox's Sent folder and tell the app what really happened."""
    lead = db.get(lead_id) or abort(404)
    if lead["status"] == "unsure":
        row = db.one("SELECT kind FROM sends WHERE lead_id=? AND state='unsure' ORDER BY id DESC LIMIT 1", (lead_id,))
        if result == "was_sent":
            db.run("UPDATE sends SET state='sent' WHERE lead_id=? AND state='unsure'", (lead_id,))
            db.update(lead_id, status="sent")
        else:
            db.run("DELETE FROM sends WHERE lead_id=? AND state='unsure'", (lead_id,))
            db.update(lead_id, status="followup" if row and row["kind"] == "followup" else "drafted")
            flash("Put back in Approvals")
    return back("sent")


@app.post("/sent/<int:lead_id>/back")
def back_to_approvals(lead_id):
    db.run("UPDATE leads SET status='drafted' WHERE id=? AND status IN ('queued','practice')", (lead_id,))
    return back("sent")


PLAIN = ("from_email", "smtp_host", "smtp_port", "smtp_user", "daily_cap", "target_drafts",
         "research_limit", "budget_usd", "min_score", "excluded_domains", "excluded_types", "about_me",
         "region", "areas", "sectors", "follow_up_days", "imap_host")


@app.route("/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        was_practice = db.practice()
        for key in PLAIN:
            db.set_setting(key, request.form.get(key, "").replace("\r\n", "\n"))
        for key in config.SECRETS:  # blank means "keep what I saved before"
            if request.form.get(key, "").strip():
                db.set_setting(key, request.form[key])
        db.set_setting("practice", "1" if request.form.get("practice") else "0")
        db.set_setting("follow_ups", "1" if request.form.get("follow_ups") else "0")
        typed = request.form.get("smtp_password", "").replace(" ", "")
        if typed and ("gmail" in db.setting("smtp_host") or "google" in db.setting("smtp_host")) \
                and not re.fullmatch(r"[a-z]{16}", typed):
            flash("That does not look like a Google app password. They are exactly 16 lowercase letters, "
                  "made at myaccount.google.com/apppasswords. Your normal Google password will not work here.")
        if was_practice and not db.practice():
            db.run("UPDATE leads SET status='drafted' WHERE status='practice'")
            flash("Practice mode is off. Your practice emails are back in Approvals, ready to send for real")
        flash("Saved")
        return back("settings")
    values = {k: db.setting(k) for k in PLAIN}
    values["about_me"] = db.profile()
    values["areas"] = values["areas"] or "\n".join(config.AREAS)  # show the built-in lists so you can edit them
    values["sectors"] = values["sectors"] or "\n".join(config.SUGGESTED)
    values["imap_host"] = values["imap_host"] or inbox.imap_host()
    saved = {k: bool(db.setting(k)) for k in config.SECRETS}
    blocked = db.rows("SELECT * FROM suppression ORDER BY at DESC")
    return render_template("settings.html", v=values, saved=saved, blocked=blocked, data_dir=config.DATA_DIR,
                           follow_ups=db.setting("follow_ups") == "1", inbox=inbox.state)


@app.post("/settings/test-email")
def test_email():
    def work():
        mailer.send_test()
        return "Test email sent to your own address. Check your inbox"
    attempt(work)
    return back("settings")


@app.post("/do-not-contact")
def do_not_contact():
    db.suppress(request.form.get("value", ""), "added by hand")
    return back("settings")


@app.post("/pause")
def pause():
    db.set_setting("paused", "0" if db.setting("paused") == "1" else "1")
    return back()


db.init()


def main():
    url = f"http://127.0.0.1:{config.PORT}"
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", config.PORT)) == 0:  # already running: just show it
            webbrowser.open(url)
            return
    db.recover()
    worker.start()
    threading.Timer(1.0, webbrowser.open, [url]).start()
    print(f"Lead finder is running at {url}. Keep this window open. Close it to stop.")
    app.run(host="127.0.0.1", port=config.PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
