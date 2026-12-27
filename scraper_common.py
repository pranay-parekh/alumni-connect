"""Part of the alumni scraper (moved out of scrape_alumni.py)."""
import os
import re
from typing import Optional
from urllib.parse import urlparse
from dotenv import load_dotenv


try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None
try:
    import requests
except ImportError:
    requests = None
try:
    from pydantic import BaseModel
except ImportError:
    BaseModel = None
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# An absolute path, so it also works from PythonAnywhere tasks and web threads.
DB_PATH = os.path.join(BASE_DIR, "alumni.db")
TABLE = "alumni_profiles"

# Change in .env with GEMINI_MODEL=... if you ever get "model not found" or "tool not supported".
MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")

# Mode: "auto" (Gemini URL context with local fallback), "local", or "gemini"
DEFAULT_MODE = os.getenv("SCRAPE_MODE", "auto").strip().lower()

CHUNK_CHARS = 20000          # size of each piece of text sent to the AI in local mode
MAX_CHUNKS_PER_PAGE = 6      # safety limit so one huge page can't cost too much
MAX_PAGES = 5                # how many "Next" pages to follow per site
REQUEST_TIMEOUT_MS = 320_000
XRAY_BATCH = max(1, int(os.getenv("XRAY_BATCH", "10")))   # LinkedIn snippets sent to Gemini per request
XRAY_TRIES = int(os.getenv("GEMINI_TRIES", "2"))   # attempts per X-Ray batch (every attempt may count toward your quota)
FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "")  # optional: tried on every 2nd attempt, e.g. when MODEL is overloaded
XRAY_TIMEOUT_MS = int(float(os.getenv("XRAY_TIMEOUT_SECONDS", "150")) * 1000)   # then use the local parser
TRIES = 3                    # Gemini is asked up to 3 times if it fails

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

NEXT_WORDS = {"next", "next page", "next »", "next ›", "»", "›", ">", "older"}

# Shared with app.py, which creates the table when the site starts.
JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS scrape_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed
    pages INTEGER NOT NULL DEFAULT 0,
    found INTEGER NOT NULL DEFAULT 0,
    saved INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
"""


class ScrapeError(Exception):
    """A problem we can explain to the admin in one sentence."""


class ConfigError(ScrapeError):
    """Missing API key or package; should not trigger local fallback."""


# ==============================================================================
# Shared Gemini Client & Record Helpers
# ==============================================================================
def _client(timeout_ms: int = REQUEST_TIMEOUT_MS):
    """Create the Gemini client. google-genai is imported here, not at the top,
    so the website still starts even if the package is missing."""
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise ConfigError("GEMINI_API_KEY is not set. Put it in the .env file next to app.py.")
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise ConfigError("The google-genai package is not installed (pip install --user google-genai).")
    return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout_ms))


def _text(value) -> Optional[str]:
    """Turn whatever Gemini sent into a clean string, or None."""
    if value is None:
        return None
    value = str(value).strip()
    return None if value.lower() in ("", "null", "none", "n/a", "na", "unknown", "-") else value


def _plain_name(name) -> str:
    """Lower-case name without Mr./Ms./Dr./Prof. so 'Mr. Alan John' == 'Alan John'."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    return re.sub(r"^(?:(?:mr|mrs|ms|dr|prof|maj)(?:\.\s*|\s+))+", "", name, flags=re.I).strip().lower()


_DEGREE_ROLE_RE = (
    r"^\s*(?:bachelor|master)(?:'?s)?\s+(?:of|in|degree)\b|"
    r"^\s*(?:mba|bca|mca|b\.?\s?tech|m\.?\s?tech|b\.?\s?sc|m\.?\s?sc|ph\.?d|diploma)\b|"
    r"^\s*(?:b\.?\s?e|m\.?\s?e)\.?\s*(?:$|\(|-|in\b)|"
    r"^\s*(?:b\.?\s?e|m\.?\s?e)\.?\s+(?:in\s+)?(?:computer|cse|ece|eee|mech|civil|it\b|information|electronics|"
    r"electrical|science|biomedical|chemical|aero|automobile|artificial|data)"
)


def _tidy_role(role: Optional[str], company: Optional[str]):
    """'Associate consultant @Astutech ...' -> role 'Associate consultant', company 'Astutech'."""
    if not role:
        return role, company
    role = re.sub(r"^[^\w(]+", "", role)                      # leading emoji / symbols
    if re.search(_DEGREE_ROLE_RE, role, flags=re.I):           # a degree, not a job title
        return None, company
    role = re.sub(r"\s*(?:\.{3}|\u2026)\s*$", "", role).strip()  # Google's "..." cut-off
    role = re.sub(r"\s+(?:@|at)\s*$", "", role, flags=re.I).strip()   # dangling "At"
    m = re.search(r"\s+(?:@\s*|at\s+)(\S.*)$", role, flags=re.I)
    if m:
        cand = m.group(1).split("|")[0].strip(" .")
        role = role[:m.start()].strip()
        if cand and not company:
            company = cand
    return role or None, company


def clean_record(raw) -> Optional[dict]:
    """One alumnus from Gemini or CSV/JSON -> a tidy dict, or None if it isn't usable."""
    if not isinstance(raw, dict):
        return None
    name = _text(raw.get("name"))
    if not name or len(name) < 2 or len(name) > 120:
        return None
    record = {
        key: _text(raw.get(key))
        for key in ("batch_year", "company", "role", "department", "skills", "bio", "location", "profile_url", "source_url")
    }
    if not record["role"] and raw.get("job_role"):
        record["role"] = _text(raw.get("job_role"))
    record["role"], record["company"] = _tidy_role(record["role"], record["company"])
    record["name"] = name
    return record


def merge_people(first: list[dict], second: list[dict]) -> list[dict]:
    """Combine two lists, skipping people whose name is already in the list."""
    seen = {_plain_name(p.get("name")) for p in first}
    merged = list(first)
    for p in second:
        key = _plain_name(p.get("name"))
        if key and key not in seen:
            seen.add(key)
            merged.append(p)
    return merged


def next_page_ok(next_url: Optional[str], start_url: str, visited: set) -> bool:
    """Follow a 'next' link only if it is a web link on the same site, not seen yet."""
    if not next_url or next_url in visited:
        return False
    a, b = urlparse(next_url), urlparse(start_url)
    return a.scheme in ("http", "https") and a.netloc.lower() == b.netloc.lower()


