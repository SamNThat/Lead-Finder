"""Fixed values, plus the settings you change on the Settings page."""
import os
from pathlib import Path

ROOT = Path(__file__).parent
# Your history lives outside the app folder, so replacing the app never loses it.
DATA_DIR = Path(os.environ.get("LEADFINDER_DATA") or Path.home() / "SamiLeadFinder")
DB_PATH = DATA_DIR / "leads.db"
OUTBOX = DATA_DIR / "practice-emails"

PORT = 5055
MODEL = "claude-sonnet-5-5"
# How hard Claude thinks: "low", "medium", "high". Lower is cheaper and faster. Sonnet 5.5 defaults to "high".
EFFORT = "medium"
# US dollars, from Anthropic's price list for this model. Used for the daily budget.
PRICE_INPUT, PRICE_OUTPUT, PRICE_SEARCH = 2 / 1_000_000, 10 / 1_000_000, 0.01

SENDER_NAME = "Sami Floyd Rehman"
SIGN_OFF = "Sami"
PORTFOLIO_URL = "https://samifr.com/"
HARD_CAP = 30
MAX_SEARCHES_PER_DAY = 8

AREAS = ["Manchester", "Salford", "Stockport", "Middleton", "Rochdale", "Oldham", "Bury", "Bolton"]
# The searches take turns: two suggested types, then one "anything goes".
SUGGESTED = [
    "recruitment agencies (not healthcare)", "lettings and property management companies",
    "commercial cleaning and facilities companies", "building maintenance and trades contractors",
    "courier and logistics companies", "accountancy and bookkeeping firms", "gyms and sports clubs",
]
OPEN = [
    "independent businesses of any kind that handle lots of bookings, quotes or paperwork",
    "growing local companies hiring office, admin or data entry staff",
    "manufacturers and wholesalers", "events, hospitality and leisure companies",
]

DEFAULTS = {
    "anthropic_key": "", "ch_key": "",
    "from_email": "", "smtp_host": "smtp.gmail.com", "smtp_port": "587", "smtp_user": "", "smtp_password": "",
    "practice": "1", "paused": "0",
    "daily_cap": "15", "target_drafts": "20", "research_limit": "30", "budget_usd": "2.00", "min_score": "50",
    "excluded_domains": "",
    "excluded_types": "healthcare or care staffing agencies; care homes and care providers; "
                      "software, web, app, IT or digital marketing agencies (competitors)",
    "about_me": "", "search_pointer": "0",
    # Where and what to look for. Blank areas/sectors mean "use the built-in lists above".
    "region": "Greater Manchester, UK", "areas": "", "sectors": "", "queued_searches": "[]",
    # One polite nudge, only to people who have not replied, only after you approve it.
    "follow_ups": "1", "follow_up_days": "5",
    # Reading your inbox to spot replies and bounces. Blank = guessed from the SMTP server.
    "imap_host": "",
}
SECRETS = ("anthropic_key", "ch_key", "smtp_password")
