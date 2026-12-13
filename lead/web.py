"""Reads a company's public website: text, contact email and registered company number."""
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

AGENT = "SamiLeadFinder/1.0 (+https://samifr.com/)"
MAX_BYTES = 1_500_000
PRIORITY = ("contact", "about", "privacy", "service", "career", "job", "vacanc", "book", "terms")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
GENERIC = ("info", "hello", "contact", "enquiries", "enquiry", "office", "admin", "sales", "team", "mail")
# Mailboxes meant for something else. Pitching to these annoys people.
AVOID = ("career", "job", "recruit", "hr", "privacy", "dpo", "data", "gdpr", "noreply", "no-reply",
         "complaint", "account", "invoice", "payroll", "abuse", "press", "support", "webmaster")
KEYWORD_RE = re.compile(r"(company|registered|registration|reg\.? ?no)", re.I)
NUMBER_RE = re.compile(r"\b((?:SC|NI|OC|SO|NC)\d{6}|\d{7,8})\b")


def domain_of(url):
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def normalise_url(raw):
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    p = urlparse(raw)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname:
        raise ValueError(f"Not a website address: {raw}")
    return f"{p.scheme}://{p.netloc}/"


def is_public(host):
    """Refuse addresses inside your own network, so a bad link cannot poke at your router."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def fetch(url, kinds=("text/html",)):
    """Return (final_url, text) or None."""
    for _ in range(5):
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not is_public(p.hostname or ""):
            return None
        try:
            r = requests.get(url, headers={"User-Agent": AGENT}, timeout=12, stream=True, allow_redirects=False)
        except requests.RequestException:
            return None
        with r:
            if r.is_redirect:
                url = urljoin(url, r.headers.get("location", ""))
                continue
            if r.status_code != 200 or not r.headers.get("content-type", "").lower().startswith(kinds):
                return None
            data = b""
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > MAX_BYTES:
                    break
            charset = r.encoding if "charset" in r.headers.get("content-type", "").lower() else "utf-8"
            return url, data.decode(charset or "utf-8", errors="replace")
    return None


def robots_for(website):
    parser = RobotFileParser()
    got = fetch(urljoin(website, "/robots.txt"), kinds=("text/plain",))
    parser.parse(got[1].splitlines() if got else [])
    return parser


def parse_page(url, html):
    soup = BeautifulSoup(html, "html.parser")
    links, mails = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:"):
            mails.update(EMAIL_RE.findall(href[7:].split("?")[0]))
        else:
            full = urljoin(url, href).split("#")[0]
            if domain_of(full) == domain_of(url):
                links.append(full)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    mails.update(EMAIL_RE.findall(text))
    return {"url": url, "title": title, "text": text, "links": links, "emails": mails}


def crawl(website, max_pages=6):
    robots = robots_for(website)
    queue, seen, pages = [website], set(), []
    while queue and len(pages) < max_pages:
        url = queue.pop(0)
        if url in seen or not robots.can_fetch(AGENT, url):
            continue
        seen.add(url)
        got = fetch(url)
        if not got:
            continue
        page = parse_page(*got)
        pages.append(page)
        if len(pages) == 1:
            def rank(link):
                path = urlparse(link).path.lower()
                return next((i for i, w in enumerate(PRIORITY) if w in path), len(PRIORITY))
            queue = sorted((l for l in dict.fromkeys(page["links"]) if rank(l) < len(PRIORITY)), key=rank)
    return pages


def company_numbers(text):
    found = []
    for m in KEYWORD_RE.finditer(text):
        window = text[m.end(): m.end() + 90]
        for n in NUMBER_RE.finditer(window):
            before = window[max(0, n.start() - 20): n.start()].lower()
            if any(w in before for w in ("vat", "ico", "data protection", "tel", "phone", "charity")):
                continue
            number = n.group(1).upper().zfill(8)
            if number not in found:
                found.append(number)
    return found


def pick_email(emails, domains):
    """Only addresses on the company's own domain. Shared inboxes beat named people."""
    options = []
    for e in sorted({e.lower().strip(".") for e in emails}):
        local, _, host = e.partition("@")
        if host.removeprefix("www.") not in domains or any(local.startswith(a) for a in AVOID):
            continue
        options.append((0 if local in GENERIC else 1, e))
    if not options:
        return None, None
    rank, email = min(options)
    return email, "shared inbox" if rank == 0 else "named person"
