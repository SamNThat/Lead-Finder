"""Joins the steps together: find -> check and score -> draft."""
from lead import ai, companies_house, db, mailer, scoring, web

FINISHED = ("sent", "skipped", "practice", "queued", "sending", "unsure")


def add_website(raw, name="", priority=0, source=""):
    url = web.normalise_url(raw)
    domain = web.domain_of(url)
    if domain in db.excluded_domains() or db.is_suppressed("", domain):
        return False
    return db.add_lead(domain, url, name, priority, source)


def find(sector, area):
    known = [l["domain"] for l in db.leads()][:150] + sorted(db.excluded_domains())
    added = 0
    for company in ai.discover(sector, area, known):
        try:
            added += add_website(company["website"], company.get("name", ""), source=sector)
        except ValueError:
            continue
    return added


def match_company(numbers, name, site_text, domain, key):
    """Return (company, name_checked)."""
    fallback = None
    for number in numbers[:4]:
        company = companies_house.get_company(number, key)
        if not company:
            continue
        if companies_house.name_matches(company["legal_name"], site_text, domain):
            return company, True
        fallback = fallback or company
    number = companies_house.find_by_name(name, site_text, key) if name else None
    if number:
        return companies_house.get_company(number, key), True
    return fallback, False


def _keep(lead_id):
    """If you dealt with this company while we were working on it, your decision stands."""
    current = db.get(lead_id)["status"]
    return current if current in FINISHED else None


def research(lead_id):
    lead = db.get(lead_id)
    key = db.setting("ch_key")
    pages = web.crawl(lead["website"])
    if not pages:
        db.update(lead_id, status=_keep(lead_id) or "error", priority=0,
                  error="Could not read the website (blocked, offline or not allowed)")
        return
    text = " ".join(f"{p['title']} {p['text']}" for p in pages)
    domains = {lead["domain"], web.domain_of(pages[0]["url"])}  # some sites redirect .co.uk to .com
    email, kind = web.pick_email(set().union(*(p["emails"] for p in pages)), domains)
    name = lead["name"] or pages[0]["title"].split("|")[0].split(" - ")[0].strip()

    confirmed = lead["details"].get("confirmed_number")
    if confirmed:
        company, checked = companies_house.get_company(confirmed, key), True
    else:
        company, checked = match_company(web.company_numbers(text), name, text, lead["domain"], key)

    details = {"company": company, "name_checked": checked, "confirmed_number": confirmed}
    # Free checks come first: do not pay Claude to read a company you could never email.
    early = scoring.blockers({**lead, "email": email, "details": details})
    if early:
        db.update(lead_id, details=details, email=email, email_kind=kind, name=name, score=None,
                  status=_keep(lead_id) or "blocked", error=early[0], priority=0)
        return

    db.log("research")
    analysis = ai.analyse(pages, db.profile())
    for field in ("signals", "ai_opportunities"):
        analysis[field] = scoring.verify_quotes(analysis.get(field, []), text)
    total, parts = scoring.score(analysis, company, kind, text)
    details.update(analysis=analysis, parts=parts)
    db.update(lead_id, details=details, score=total, email=email, email_kind=kind, priority=0,
              name=analysis.get("company_name") or name,
              status=_keep(lead_id) or ("blocked" if analysis.get("excluded") else "researched"),
              error=f"Excluded: {analysis.get('excluded_reason', '')}" if analysis.get("excluded") else None)


def draft_followup(lead_id):
    """One gentle nudge, ever, to a company that has not answered. It waits in Approvals like any email."""
    lead = db.get(lead_id)
    first = db.one("SELECT * FROM sends WHERE lead_id=? AND kind='first' AND state='sent' ORDER BY id LIMIT 1",
                   (lead_id,))
    if not first or lead["status"] not in ("sent", "followup"):
        raise RuntimeError("There is no sent email to follow up")
    if first["outcome"]:
        raise RuntimeError("They have already answered")
    if db.one("SELECT 1 x FROM sends WHERE lead_id=? AND kind='followup'", (lead_id,)):
        raise RuntimeError("You have already followed up with this company")
    reply = ai.write_followup(lead["details"].get("analysis") or {}, db.profile(), first["body"] or "")
    subject = first["subject"] or "Hello"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    db.update(lead_id, subject=mailer.tidy(subject), body=mailer.tidy(reply["body"]), status="followup", error=None)


def draft(lead_id):
    lead = db.get(lead_id)
    if not lead["details"].get("analysis"):
        raise RuntimeError("Check this company first")
    reasons = scoring.blockers(lead)
    if reasons:
        db.update(lead_id, status="blocked", error=reasons[0])
        raise RuntimeError("; ".join(reasons))
    email = ai.write_email(lead["details"]["analysis"], db.profile())
    if _keep(lead_id):
        return
    db.update(lead_id, subject=mailer.tidy(email["subject"]), body=mailer.tidy(email["body"]),
              status="drafted", error=None)
