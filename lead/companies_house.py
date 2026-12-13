"""Companies House is the official UK register. We use it to check who we are allowed to email."""
import re

import requests

BASE = "https://api.company-information.service.gov.uk"


def get_company(number, key):
    r = requests.get(f"{BASE}/company/{number}", auth=(key, ""), timeout=15)
    if r.status_code == 404:
        return None
    if r.status_code == 401:
        raise RuntimeError("Companies House rejected the API key. Check it in Settings.")
    r.raise_for_status()
    d = r.json()
    return {
        "number": d.get("company_number", number),
        "legal_name": d.get("company_name", ""),
        "type": d.get("type", ""),
        "status": d.get("company_status", ""),
        "incorporated": d.get("date_of_creation", ""),
        "accounts": (d.get("accounts", {}).get("last_accounts") or {}).get("type", ""),
        "postcode": d.get("registered_office_address", {}).get("postal_code", ""),
    }


def _words(s):
    s = s.lower().replace("&", " and ")
    return [w for w in re.findall(r"[a-z0-9]+", s) if w not in ("limited", "ltd", "llp", "plc", "the", "uk")]


def name_matches(legal_name, site_text, domain):
    """Is this really the website's own company, and not (say) the firm that built the site?"""
    name = _words(legal_name)
    core = "".join(name)
    if len(core) < 3:
        return False
    label = "".join(_words(domain.split(".")[0]))
    in_text = f" {' '.join(name)} " in f" {' '.join(_words(site_text))} "
    return in_text or core == label or (len(core) >= 6 and core in label)


def search(name, key):
    r = requests.get(f"{BASE}/search/companies", params={"q": name, "items_per_page": 5}, auth=(key, ""), timeout=15)
    if r.status_code == 401:
        raise RuntimeError("Companies House rejected the API key. Check it in Settings.")
    r.raise_for_status()
    return r.json().get("items", [])


def find_by_name(name, site_text, key):
    """For sites that do not print their number. Both the name AND the postcode must match."""
    wanted = _words(name)
    if len("".join(wanted)) < 4:
        return None
    compact = re.sub(r"\s", "", site_text).upper()
    for item in search(name, key):
        postcode = re.sub(r"\s", "", (item.get("address") or {}).get("postal_code", "")).upper()
        if _words(item.get("title", "")) == wanted and postcode and postcode in compact:
            return item["company_number"]
    return None
