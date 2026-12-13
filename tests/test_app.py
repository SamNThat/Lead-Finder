"""Run with:  pytest   (no API keys or internet needed; everything outside is faked)."""
import smtplib
import sqlite3
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate
from types import SimpleNamespace

import pytest

import app as webapp
import config
from lead import ai, companies_house, db, inbox, mailer, pipeline, scoring, web, worker

SITE = """<html><head><title>Acme Lettings</title></head><body>
<p>To book a viewing please phone us or email and we will call you back.</p>
<p>Send us your details and we will type up your tenancy application.</p>
<a href="mailto:info@acmelettings.co.uk">Email</a> <a href="mailto:careers@acmelettings.co.uk">Jobs</a>
<p>Acme Lettings Ltd, registered in England, company number 01234567. VAT number 123456789. M24 6AB</p>
</body></html>"""
COMPANY = {"number": "01234567", "legal_name": "ACME LETTINGS LTD", "type": "ltd", "status": "active",
           "incorporated": "2015-01-01", "accounts": "micro-entity", "postcode": "EC1A 1BB"}
ANALYSIS = {"company_name": "Acme Lettings", "what_they_do": "Lettings", "excluded": False, "excluded_reason": "",
            "has_inhouse_tech": False, "fit": 4, "fit_reason": "booking", "idea": "online booking",
            "closest_project": "recruitment system",
            "signals": [{"problem": "phone booking", "quote": "please phone us or email", "strength": 3},
                        {"problem": "made up", "quote": "we keep everything in spreadsheets", "strength": 3}],
            "ai_opportunities": [{"automation": "read applications", "strength": 2,
                                  "quote": "we will type up your tenancy application"}]}
calls = []


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    calls.clear()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "OUTBOX", tmp_path / "out")
    db.init()
    for k, v in {"anthropic_key": "a", "ch_key": "c", "practice": "0", "from_email": "sami@example.org",
                 "smtp_password": "p"}.items():
        db.set_setting(k, v)
    monkeypatch.setattr(inbox, "fetch_recent", lambda since: [])  # never touch a real mailbox in tests
    monkeypatch.setattr(web, "crawl", lambda url: [web.parse_page("https://acmelettings.co.uk/", SITE)])
    monkeypatch.setattr(companies_house, "get_company", lambda n, k: dict(COMPANY))
    monkeypatch.setattr(companies_house, "search", lambda n, k: [])
    monkeypatch.setattr(ai, "analyse", lambda pages, profile: calls.append("analyse") or {
        **ANALYSIS, "signals": list(ANALYSIS["signals"]), "ai_opportunities": list(ANALYSIS["ai_opportunities"])})
    monkeypatch.setattr(ai, "write_email", lambda a, p: {"subject": "Viewing bookings",
                                                         "body": "Hi there,\n\nAn idea — online booking?"})


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "deliver", sent.append)
    return sent


def checked(domain="acmelettings.co.uk"):
    db.add_lead(domain, f"https://{domain}/")
    lead_id = db.one("SELECT id FROM leads WHERE domain=?", (domain,))["id"]
    pipeline.research(lead_id)
    return lead_id


def drafted():
    lead_id = checked()
    pipeline.draft(lead_id)
    return lead_id


def other_draft(domain="two.co.uk"):
    lead_id = checked(domain)
    db.update(lead_id, status="drafted", email=f"info@{domain}", subject="s", body="b",
              details={"company": COMPANY, "name_checked": True, "analysis": ANALYSIS, "parts": []})
    return lead_id


def test_score_covers_apps_ai_and_portfolio_using_only_real_quotes():
    lead = db.get(checked())
    assert lead["email"] == "info@acmelettings.co.uk"
    assert len(lead["details"]["analysis"]["signals"]) == 1
    # app need 10 + AI 7 + portfolio 20 + pay (6 + 4) + reach 10 + local 10
    assert lead["score"] == 67
    assert lead["status"] == "researched"


def test_no_money_spent_on_companies_we_cannot_email(monkeypatch):
    monkeypatch.setattr(companies_house, "get_company", lambda n, k: {**COMPANY, "status": "dissolved"})
    assert db.get(checked())["status"] == "blocked"
    assert calls == []


@pytest.mark.parametrize("change", [{"type": "registered-society-non-jurisdictional"}, {"accounts": "dormant"}])
def test_ineligible_types(monkeypatch, change):
    monkeypatch.setattr(companies_house, "get_company", lambda n, k: {**COMPANY, **change})
    assert db.get(checked())["status"] == "blocked"


def test_name_lookup_needs_name_and_postcode(monkeypatch):
    item = {"title": "ACME LETTINGS LTD", "company_number": "09999999", "address": {"postal_code": "M24 6AB"}}
    monkeypatch.setattr(companies_house, "search", lambda n, k: [item])
    assert companies_house.find_by_name("Acme Lettings", "Visit us at M24 6AB", "k") == "09999999"
    assert companies_house.find_by_name("Acme Lettings", "Visit us at M1 1AA", "k") is None
    assert companies_house.find_by_name("Acme Homes", "Visit us at M24 6AB", "k") is None


def test_approve_sends_once(outbox):
    lead_id = drafted()
    mailer.send(lead_id)
    with pytest.raises(RuntimeError, match="already been dealt with"):
        mailer.send(lead_id)
    text = outbox[0].get_body(("plain",)).get_content()
    assert len(outbox) == 1 and "no thanks" in text and "—" not in text
    assert db.get(lead_id)["status"] == "sent"


def test_over_limit_waits_then_worker_sends_next_day(outbox, monkeypatch):
    monkeypatch.setattr(pipeline, "find", lambda sector, area: 0)
    db.set_setting("daily_cap", "1")
    mailer.send(drafted())
    second = other_draft()
    assert "Daily limit" in mailer.send(second)
    worker.step()
    assert len(outbox) == 1
    db.run("UPDATE sends SET at='2000-01-01T00:00:00+00:00'")  # pretend a day passed
    worker.step()
    assert len(outbox) == 2 and db.get(second)["status"] == "sent"


def test_opt_out_is_respected(outbox):
    lead_id = drafted()
    db.suppress("info@acmelettings.co.uk")
    with pytest.raises(RuntimeError, match="do-not-contact"):
        mailer.send(lead_id)
    assert outbox == []


def test_failed_login_keeps_the_draft(monkeypatch):
    def boom(msg):
        raise smtplib.SMTPAuthenticationError(535, b"no")
    monkeypatch.setattr(mailer, "deliver", boom)
    lead_id = drafted()
    with pytest.raises(RuntimeError, match="Not sent"):
        mailer.send(lead_id)
    assert db.get(lead_id)["status"] == "drafted" and db.sent_today() == 0


def test_dropped_line_is_never_retried(monkeypatch):
    def boom(msg):
        raise smtplib.SMTPServerDisconnected("gone")
    monkeypatch.setattr(mailer, "deliver", boom)
    lead_id = drafted()
    with pytest.raises(RuntimeError, match="Not certain"):
        mailer.send(lead_id)
    assert db.get(lead_id)["status"] == "unsure" and db.sent_today() == 1


def test_worker_fills_approvals_then_pauses(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "find", lambda s, a: searched.append(s) or pipeline.add_website("acmelettings.co.uk"))
    db.set_setting("target_drafts", "1")
    for _ in range(5):
        worker.step()
    assert db.count("drafted") == 1 and len(searched) == 1
    assert "Waiting for you" in worker.status["text"]


def test_worker_stops_at_budget(monkeypatch):
    monkeypatch.setattr(pipeline, "find", lambda s, a: pytest.fail("should not search"))
    db.log("claude", 5.0)
    worker.step()
    assert "budget" in worker.status["text"]


def test_searches_include_open_ones():
    sectors = []
    for n in range(12):
        db.set_setting("search_pointer", n)
        sectors.append(worker.next_search()[1])
    assert sum(s in config.OPEN for s in sectors) == 4
    assert len({s for s in sectors if s in config.SUGGESTED}) == 7


def test_everything_is_remembered_after_restart(outbox):
    mailer.send(drafted())
    db.init()
    db.recover()
    assert db.already_contacted("info@acmelettings.co.uk", "acmelettings.co.uk")
    assert db.rows("SELECT subject, body FROM sends")[0]["subject"] == "Viewing bookings"
    assert pipeline.add_website("acmelettings.co.uk") is False
    assert db.setting("from_email") == "sami@example.org"


def test_practice_then_real(outbox):
    db.set_setting("practice", "1")
    lead_id = drafted()
    mailer.send(lead_id)
    assert outbox == [] and db.get(lead_id)["status"] == "practice"
    client, local = webapp.app.test_client(), {"base_url": "http://127.0.0.1:5055"}
    client.post("/settings", data={"token": webapp.FORM_TOKEN, "from_email": "sami@example.org"}, **local)
    assert db.get(lead_id)["status"] == "drafted"
    assert db.setting("smtp_password") == "p"  # blank secret box keeps the saved one


def test_screens_and_buttons(outbox):
    client, local = webapp.app.test_client(), {"base_url": "http://127.0.0.1:5055"}
    lead_id = drafted()
    for path in ("/", "/approvals", "/leads", f"/leads/{lead_id}", "/sent", "/settings", "/status",
                 "/export/leads.csv", "/export/sent.csv"):
        assert client.get(path, **local).status_code == 200, path
    assert b'"p"' not in client.get("/settings", **local).data
    assert client.get("/", base_url="http://evil.example").status_code == 403
    assert client.post(f"/approvals/{lead_id}/approve", **local).status_code == 403
    form = {"token": webapp.FORM_TOKEN, "subject": "Edited subject", "body": "Edited body"}
    client.post(f"/approvals/{lead_id}/approve", data=form, **local)
    assert outbox[0]["Subject"] == "Edited subject"
    assert b"Edited subject" in client.get("/sent", **local).data
    send_id = db.one("SELECT id FROM sends")["id"]
    client.post(f"/sent/{send_id}/said_no", data=form, **local)
    assert db.is_suppressed("info@acmelettings.co.uk", "acmelettings.co.uk")


def test_small_safety_checks(monkeypatch):
    db.set_setting("daily_cap", "500")
    assert db.daily_cap() == 30
    assert web.company_numbers("Company No: 1234567. VAT number 987654321") == ["01234567"]
    assert web.fetch("http://127.0.0.1/") is None
    assert mailer.draft_problems("Hi", "visit evil.co.uk")
    assert not companies_house.name_matches("ACE LTD", "plenty of office space", "other.co.uk")


def test_claude_calls_and_cost_tracking(monkeypatch, tmp_path):
    folder = tmp_path
    seen = []

    def create(**kw):
        seen.append(kw)
        out = '<companies>[{"name":"A","website":"https://a.co.uk"}]</companies>' if "tools" in kw \
            else '{"subject":"s","body":"b"}'
        usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=0,
                                server_tool_use=SimpleNamespace(web_search_requests=2))
        return SimpleNamespace(stop_reason="end_turn", usage=usage, content=[SimpleNamespace(type="text", text=out)])

    monkeypatch.undo()
    monkeypatch.setattr(config, "DATA_DIR", folder)
    monkeypatch.setattr(config, "DB_PATH", folder / "c.db")
    db.init()
    monkeypatch.setattr(ai, "_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    assert ai.discover("lettings", "Bury", [])[0]["website"] == "https://a.co.uk"
    assert ai.write_email(ANALYSIS, "profile") == {"subject": "s", "body": "b"}
    assert seen[1]["output_config"]["format"]["type"] == "json_schema"
    assert round(db.spend_today(), 2) == 4.04


# --- follow-ups, replies, searches and the dashboard ----------------------------------

LOCAL = {"base_url": "http://127.0.0.1:5055"}


def sent_lead(domain=None):
    lead_id = drafted() if domain is None else other_draft(domain)
    mailer.send(lead_id)
    return lead_id


def age_sends(days=6):
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    db.run("UPDATE sends SET at=?", (old,))


@pytest.fixture
def followups(monkeypatch):
    monkeypatch.setattr(ai, "write_followup", lambda a, p, first: {"body": "Hi there,\n\nOne more small idea."})
    monkeypatch.setattr(pipeline, "find", lambda s, a: 0)


def test_follow_up_is_threaded_and_sent_only_once(outbox, followups):
    lead_id = sent_lead()
    worker.step()
    assert db.get(lead_id)["status"] == "sent"  # too soon
    age_sends()
    worker.step()
    lead = db.get(lead_id)
    assert lead["status"] == "followup" and lead["subject"] == "Re: Viewing bookings"
    assert db.waiting() == 1
    assert "Already emailed" not in scoring.blockers(lead, followup=True)
    mailer.send(lead_id)
    assert len(outbox) == 2 and outbox[1]["In-Reply-To"] == outbox[0]["Message-ID"]
    assert db.get(lead_id)["status"] == "sent"
    assert [r["kind"] for r in db.rows("SELECT kind FROM sends ORDER BY id")] == ["first", "followup"]
    age_sends(20)
    worker.step()
    assert db.get(lead_id)["status"] == "sent" and db.due_followups(5) == []  # one nudge, ever


def test_nobody_who_replied_is_followed_up(outbox, followups):
    lead_id = sent_lead()
    age_sends()
    db.set_outcome(lead_id, "replied")
    assert db.due_followups(5) == []
    with pytest.raises(RuntimeError, match="already answered"):
        pipeline.draft_followup(lead_id)


def test_reply_after_a_follow_up_was_drafted_stops_it_sending(outbox, followups):
    lead_id = sent_lead()
    age_sends()
    worker.step()
    db.set_outcome(lead_id, "replied")
    with pytest.raises(RuntimeError, match="already replied"):
        mailer.send(lead_id)
    assert len(outbox) == 1 and db.get(lead_id)["status"] == "followup"


def test_skipping_a_follow_up_keeps_it_skipped(outbox, followups):
    lead_id = sent_lead()
    age_sends()
    worker.step()
    client = webapp.app.test_client()
    page = client.get("/approvals", **LOCAL).data
    assert b"Check your inbox first" in page and b"Follow-up" in page
    client.post(f"/approvals/{lead_id}/skip", data={"token": webapp.FORM_TOKEN}, **LOCAL)
    assert db.get(lead_id)["status"] == "sent"
    worker.step()
    assert db.get(lead_id)["status"] == "sent"  # the worker does not write it again


def test_follow_up_in_practice_mode_stays_in_the_queue(outbox, followups):
    lead_id = sent_lead()
    age_sends()
    worker.step()
    db.set_setting("practice", "1")
    assert "Practice mode" in mailer.send(lead_id)
    assert len(outbox) == 1 and db.get(lead_id)["status"] == "followup"


def reply(sender, subject, body, date=None):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, "sami@example.org", subject
    msg["Date"] = date or formatdate()
    msg.set_content(body)
    return msg


def test_inbox_spots_replies_optouts_and_bounces(outbox):
    keen, no, bounced = sent_lead(), sent_lead("two.co.uk"), sent_lead("three.co.uk")
    mail = [
        reply("info@acmelettings.co.uk", "Automatic reply: away", "I am out of the office"),
        reply("Anna <info@acmelettings.co.uk>", "Re: Viewing bookings", "Sounds interesting, can we talk Thursday?"),
        reply("info@two.co.uk", "Re: x", "No thanks, not interested.\n\n> Hi there, an idea for you"),
        reply("MAILER-DAEMON@mail.example.org", "Undelivered Mail Returned to Sender", "Could not deliver to info@three.co.uk"),
    ]
    assert inbox.check(fetch=lambda since: mail) == 3
    outcomes = {r["lead_id"]: r["outcome"] for r in db.rows("SELECT lead_id, outcome FROM sends")}
    assert outcomes == {keen: "replied", no: "said_no", bounced: "bounced"}
    assert db.is_suppressed("info@two.co.uk", "two.co.uk") and db.is_suppressed("info@three.co.uk", "three.co.uk")
    assert not db.is_suppressed("info@acmelettings.co.uk", "acmelettings.co.uk")
    assert inbox.check(fetch=lambda since: mail) == 0  # nothing changes the second time


def test_inbox_ignores_old_mail_and_quoted_text(outbox):
    sent_lead("two.co.uk")
    old = reply("info@two.co.uk", "Re: s", "No thanks", date="Mon, 01 Jan 2001 00:00:00 +0000")
    quoted = reply("info@two.co.uk", "Re: s", "Interesting, call me.\n\nOn Mon, 1 Jan 2030, Sami wrote:\n> reply \"no thanks\"")
    assert inbox.check(fetch=lambda since: [old]) == 0
    assert inbox.check(fetch=lambda since: [quoted]) == 1
    assert db.one("SELECT outcome FROM sends")["outcome"] == "replied"


def test_a_broken_mailbox_never_stops_the_worker(monkeypatch):
    def boom(since):
        raise RuntimeError("Your mailbox refused the login")
    monkeypatch.setattr(inbox, "fetch_recent", boom)
    db.run("INSERT INTO sends (lead_id,email,domain,state,at) VALUES (1,'a@b.co','b.co','sent',?)", (db.now(),))
    assert inbox.check_quietly() == 0 and "refused" in inbox.state["error"]


def test_search_you_type_in_runs_next_with_its_own_location(monkeypatch):
    seen = []
    monkeypatch.setattr(pipeline, "find", lambda s, a: seen.append((s, a)) or 0)
    client = webapp.app.test_client()
    client.post("/search/now", data={"token": webapp.FORM_TOKEN, "sector": "dental practices", "area": "Leeds"}, **LOCAL)
    assert db.queued_searches() == [{"sector": "dental practices", "area": "Leeds, UK"}]
    worker.step()
    assert seen == [("dental practices", "Leeds, UK")] and db.queued_searches() == []
    client.post("/search/now", data={"token": webapp.FORM_TOKEN, "sector": "x"}, **LOCAL)
    assert db.queued_searches() == []  # too short to be a real search


def test_find_more_like_this_queues_a_search():
    lead_id = checked()
    client = webapp.app.test_client()
    client.post(f"/leads/{lead_id}/similar", data={"token": webapp.FORM_TOKEN}, **LOCAL)
    queued = db.queued_searches()
    assert len(queued) == 1 and "similar to Acme Lettings" in queued[0]["sector"]


def test_your_own_areas_and_sectors_are_used():
    db.set_setting("areas", "Leeds\nYork")
    db.set_setting("sectors", "vets")
    assert worker.next_search()[1:] == ("vets", "Leeds")
    db.set_setting("search_pointer", 2)
    assert worker.next_search()[1] in config.OPEN


def test_leads_remember_what_found_them_and_replies_are_counted(monkeypatch, outbox):
    monkeypatch.setattr(ai, "discover", lambda sector, area, known: [{"name": "A", "website": "https://a.co.uk"}])
    assert pipeline.find("dental practices", "Leeds, UK") == 1
    assert db.one("SELECT source FROM leads WHERE domain='a.co.uk'")["source"] == "dental practices"
    lead_id = sent_lead()
    db.update(lead_id, source="lettings agents")
    db.set_outcome(lead_id, "interested")
    assert db.by_source() == [{"source": "lettings agents", "sent": 1, "replied": 1, "interested": 1}]
    assert dict(db.funnel())["Emailed"] == 1 and dict(db.funnel())["Interested"] == 1


def test_csv_export_cannot_run_formulas(outbox):
    lead_id = checked()
    db.update(lead_id, name="=HYPERLINK(\"http://evil.example\")")
    body = webapp.app.test_client().get("/export/leads.csv", **LOCAL).data.decode("utf-8-sig")
    assert "'=HYPERLINK" in body and ",=HYPERLINK" not in body


def test_notes_are_saved_and_survive_a_recheck():
    lead_id = checked()
    client = webapp.app.test_client()
    client.post(f"/leads/{lead_id}/notes", data={"token": webapp.FORM_TOKEN, "notes": "Spoke to Dee"}, **LOCAL)
    pipeline.research(lead_id)
    assert db.get(lead_id)["notes"] == "Spoke to Dee"
    assert b"Spoke to Dee" in client.get(f"/leads/{lead_id}", **LOCAL).data


def test_dashboard_and_sent_pages_with_real_data(outbox):
    lead_id = sent_lead()
    db.set_outcome(lead_id, "replied")
    client = webapp.app.test_client()
    home = client.get("/", **LOCAL).data
    assert b"Pipeline" in home and b"Find more clients" in home
    assert b"Replied" in client.get("/sent", **LOCAL).data
    client.post(f"/sent/{db.one('SELECT id FROM sends')['id']}/won", data={"token": webapp.FORM_TOKEN}, **LOCAL)
    assert db.one("SELECT outcome FROM sends")["outcome"] == "won"


def test_old_database_gets_the_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE leads (id INTEGER PRIMARY KEY, domain TEXT UNIQUE NOT NULL, website TEXT NOT NULL, name TEXT,"
        " email TEXT, email_kind TEXT, score INTEGER, status TEXT NOT NULL DEFAULT 'new', subject TEXT, body TEXT,"
        " details TEXT NOT NULL DEFAULT '{}', error TEXT, priority INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL);"
        "CREATE TABLE sends (id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL, email TEXT NOT NULL, domain TEXT NOT NULL,"
        " subject TEXT, body TEXT, state TEXT NOT NULL, outcome TEXT, at TEXT NOT NULL);"
        "INSERT INTO sends (lead_id,email,domain,state,at) VALUES (1,'a@b.co','b.co','sent','2025-01-01T00:00:00+00:00');")
    con.close()
    monkeypatch.setattr(config, "DB_PATH", path)
    db.init()
    db.init()  # running it twice is harmless
    assert db.one("SELECT kind, message_id FROM sends") == {"kind": "first", "message_id": None}


def test_login_failure_means_not_sent_and_the_draft_is_kept(monkeypatch):
    class Refuses:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, user, password): raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        def send_message(self, msg): raise AssertionError("nothing may be sent after a failed login")
    monkeypatch.setattr(mailer.smtplib, "SMTP", Refuses)
    lead_id = drafted()
    with pytest.raises(RuntimeError, match="would not let you log in"):
        mailer.send(lead_id)
    assert db.get(lead_id)["status"] == "drafted" and db.sent_today() == 0


def test_you_can_resolve_an_unsure_send_either_way(monkeypatch):
    def boom(msg):
        raise smtplib.SMTPServerDisconnected("gone")
    monkeypatch.setattr(mailer, "deliver", boom)
    client = webapp.app.test_client()
    first, second = drafted(), other_draft()
    for lead_id in (first, second):
        with pytest.raises(RuntimeError, match="Not certain"):
            mailer.send(lead_id)
    assert b"Did these go?" in client.get("/sent", **LOCAL).data
    client.post(f"/sent/{first}/not_sent", data={"token": webapp.FORM_TOKEN}, **LOCAL)
    client.post(f"/sent/{second}/was_sent", data={"token": webapp.FORM_TOKEN}, **LOCAL)
    assert db.get(first)["status"] == "drafted" and db.get(second)["status"] == "sent"
    assert [r["lead_id"] for r in db.rows("SELECT lead_id FROM sends")] == [second]
    assert db.rows("SELECT state FROM sends")[0]["state"] == "sent"


def test_normal_google_password_is_flagged_when_saved():
    client = webapp.app.test_client()
    db.set_setting("smtp_host", "smtp.gmail.com")
    page = client.post("/settings", data={"token": webapp.FORM_TOKEN, "smtp_host": "smtp.gmail.com",
                                          "smtp_password": "MyNormal#Pass12"}, follow_redirects=True, **LOCAL).data
    assert b"does not look like a Google app password" in page
    page = client.post("/settings", data={"token": webapp.FORM_TOKEN, "smtp_host": "smtp.gmail.com",
                                          "smtp_password": "abcd efgh ijkl mnop"}, follow_redirects=True, **LOCAL).data
    assert b"does not look like" not in page


def test_email_has_a_styled_signature_and_a_plain_text_twin(outbox):
    lead_id = drafted()
    db.update(lead_id, body="Hi there,\n\nAn <b>idea</b> for you & yours.\nSecond line.")
    mailer.send(lead_id)
    msg = outbox[0]
    plain, page = msg.get_body(("plain",)).get_content(), msg.get_body(("html",)).get_content()
    assert "no thanks" in plain and "https://samifr.com/" in plain
    assert "#1d4ed8" in page and "https://samifr.com/" in page and "no thanks" in page
    assert "&lt;b&gt;idea&lt;/b&gt; for you &amp; yours.<br>Second line." in page  # their text can never inject markup
    assert "<b>idea</b>" not in page


def test_email_writer_is_told_to_keep_subjects_human(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.undo()  # the shared setup fakes write_email; this test needs the real one
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "s.db")
    db.init()

    def create(**kw):
        seen.update(kw)
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, server_tool_use=None)
        return SimpleNamespace(stop_reason="end_turn", usage=usage,
                               content=[SimpleNamespace(type="text", text='{"subject":"s","body":"b"}')])

    monkeypatch.setattr(ai, "_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    ai.write_email(ANALYSIS, "profile")
    assert "real person" in seen["system"] and "Never use the words AI" in seen["system"]
