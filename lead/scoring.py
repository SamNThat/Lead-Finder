"""The score out of 100, and the separate yes/no question: may we email them at all?

Claude only reports what it sees. The points are added up here, so the same facts always
give the same score and you can see where every point came from.
"""
import re
from datetime import date

from lead import db

CORPORATE_TYPES = {
    "ltd", "plc", "llp", "private-unlimited", "old-public-company", "scottish-partnership",
    "private-limited-guarant-nsc", "private-limited-guarant-nsc-limited-exemption",
    "private-limited-shares-section-30-exemption",
}
STRENGTH_POINTS = {1: 4, 2: 7, 3: 10}
GM_POSTCODE = re.compile(r"\b((?:M|BL|OL|SK|WN|WA)\d[\dA-Z]?)\s?\d[A-Z]{2}\b")


def _plain(s):
    s = s.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip(" .\"'")


def verify_quotes(items, site_text):
    """Throw away any 'evidence' that is not really written on their website."""
    haystack = _plain(site_text)
    seen, kept = set(), []
    for item in items:
        quote = _plain(item.get("quote", ""))
        if len(quote) >= 12 and quote in haystack and quote not in seen:
            seen.add(quote)
            kept.append(item)
    return kept


def _evidence(items):
    return min(20, sum(STRENGTH_POINTS.get(i.get("strength"), 0) for i in items))


def score(analysis, company, email_kind, site_text=""):
    company = company or {}
    signals, ai_uses = analysis.get("signals", []), analysis.get("ai_opportunities", [])
    fit = 5 * max(0, min(5, analysis.get("fit", 0)))

    age = 0
    if company.get("incorporated"):
        years = (date.today() - date.fromisoformat(company["incorporated"])).days / 365.25
        age = 6 if years >= 3 else 3 if years >= 1 else 0
    accounts = company.get("accounts", "")
    size = {"full": 9, "medium": 9, "group": 9, "audit-exemption-subsidiary": 9, "small": 7,
            "total-exemption-full": 7, "total-exemption-small": 7, "unaudited-abridged": 7,
            "micro-entity": 4}.get(accounts, 2 if company else 0)

    reach = {"shared inbox": 10, "named person": 6}.get(email_kind, 0)
    # A registered office is often the accountant's, so an address on their own site wins.
    on_site = GM_POSTCODE.search(site_text)
    postcode = on_site.group(0) if on_site else company.get("postcode", "").upper()
    local = 10 if re.match(r"M\d", postcode) else 8 if re.match(r"(BL|OL|SK|WN|WA)\d", postcode) else 0

    parts = [
        {"label": "Needs a web or mobile app", "points": _evidence(signals), "max": 20,
         "why": f"{len(signals)} quote(s) from their site"},
        {"label": "Could use AI automation", "points": _evidence(ai_uses), "max": 20,
         "why": f"{len(ai_uses)} quote(s) from their site"},
        {"label": "Matches your portfolio", "points": fit, "max": 25, "why": analysis.get("fit_reason", "")},
        {"label": "Likely able to pay", "points": age + size, "max": 15,
         "why": f"started {company.get('incorporated') or '?'}, accounts: {accounts or '?'}"},
        {"label": "Easy to reach", "points": reach, "max": 10, "why": email_kind or "no email found"},
        {"label": "Local", "points": local, "max": 10, "why": postcode or "no postcode"},
    ]
    if analysis.get("has_inhouse_tech"):
        parts.append({"label": "Has its own tech team", "points": -20, "max": 0, "why": "less likely to hire you"})
    total = max(0, min(100, sum(p["points"] for p in parts)))
    return (0 if analysis.get("excluded") else total), parts


def blockers(lead, followup=False):
    """Every reason not to email this company. An empty list means you may."""
    d = lead["details"]
    company, analysis = d.get("company"), d.get("analysis", {})
    out = []
    if lead["domain"] in db.excluded_domains():
        out.append("Website is on your excluded list")
    if analysis.get("excluded"):
        out.append(f"Excluded type of business: {analysis.get('excluded_reason', '')}")
    if not company:
        out.append("Not matched to Companies House (could be a sole trader, who needs to opt in first)")
    else:
        if not d.get("name_checked"):
            out.append("The company number found may belong to someone else. Check it and enter it yourself")
        if company["type"] not in CORPORATE_TYPES:
            out.append(f"Not a company or LLP (type: {company['type']})")
        if company["status"] != "active":
            out.append(f"Company status is '{company['status']}'")
        if company.get("accounts") == "dormant":
            out.append("Company is dormant")
    if not lead["email"]:
        out.append("No suitable email address on their website")
    if db.is_suppressed(lead["email"], lead["domain"]):
        out.append("On your do-not-contact list")
    if not followup and db.already_contacted(lead["email"], lead["domain"]):
        out.append("Already emailed")
    return out
