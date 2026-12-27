"""Part of the alumni scraper (moved out of scrape_alumni.py)."""
import json
import os
import re
import time
from typing import Callable, List, Optional
from urllib.parse import urljoin
from scraper_common import (BeautifulSoup, requests, BaseModel, MODEL, CHUNK_CHARS, MAX_CHUNKS_PER_PAGE, REQUEST_TIMEOUT_MS, FALLBACK_MODEL, TRIES, HEADERS, NEXT_WORDS, ScrapeError, ConfigError, _client, _text, clean_record, merge_people)


# ==============================================================================
# Mode 1: Gemini-Only Mode (URL Context Tool — for PythonAnywhere)
# ==============================================================================
PROMPT = """Open this web page and read it: {url}

Extract one record for each alumnus or alumna listed on the page, including the
authors of testimonials. Do NOT include people who are only mentioned or thanked
inside someone else's text (for example professors or guides).
Use the job title and organisation printed under a person's name as the main
source for role and company; only if none is printed, read that person's own
testimonial. Never copy details from a different person's entry.
role must be a real job title; if the person is not currently working, leave it null.
Fill batch_year and department only if the page states them for that same person.
For skills, list 2 to 5 comma-separated technical or domain skills mentioned or
directly implied by their role/testimonial (or null if unclear).
For bio, write a 1-2 sentence summary only if they have a testimonial or about text.
Use ONLY what is printed on that page. Do not use your own knowledge or any other
website. Leave absent details as null. Do not guess or make anything up.

Also give the absolute URL of the NEXT page of this same list (a "Next" or "older"
link), or null if there is no next page.

Reply with ONLY this JSON and nothing else (no markdown):
{{"alumni": [{{"name": "...", "batch_year": "...", "company": "...", "role": "...",
"department": "...", "skills": "...", "bio": "...", "location": "...", "profile_url": "..."}}],
"next_page_url": null}}
If you cannot open the page, reply {{"alumni": [], "next_page_url": null}}.
"""


def _retrieval_problem(response) -> Optional[str]:
    """Return a sentence if Gemini did NOT actually read the page, else None."""
    try:
        meta = response.candidates[0].url_context_metadata
        items = (meta.url_metadata or []) if meta else []
    except (AttributeError, IndexError, TypeError):
        items = []
    if not items:
        return "Gemini did not open the page (it may need a login or JavaScript, or be blocked)."
    statuses = [str(getattr(i.url_retrieval_status, "name", i.url_retrieval_status)).upper() for i in items]
    if any("SUCCESS" in s for s in statuses):
        return None
    if any("PAYWALL" in s for s in statuses):
        return "Gemini could not read the page because it is behind a login or paywall."
    if any("UNSAFE" in s for s in statuses):
        return "Gemini refused to open the page (marked unsafe)."
    return "Gemini could not read the page (it may be blocked or not public)."


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ScrapeError("Gemini's answer was not JSON. Try again.")
        try:
            data = json.loads(text[start:end + 1])
        except ValueError:
            raise ScrapeError("Gemini's answer was not valid JSON. Try again.")
    if not isinstance(data, dict):
        raise ScrapeError("Gemini's answer had an unexpected shape. Try again.")
    return data


def ask_gemini(url: str, log: Callable = print) -> tuple[list[dict], Optional[str]]:
    """Ask Gemini to read ONE page directly via URL context. Returns (people, next_page_url)."""
    client = _client()
    from google.genai import types

    config = types.GenerateContentConfig(
        tools=[types.Tool(url_context=types.UrlContext())],
        temperature=0.0,
    )
    for attempt in range(1, TRIES + 1):
        try:
            response = client.models.generate_content(
                model=MODEL, contents=PROMPT.format(url=url), config=config
            )
            problem = _retrieval_problem(response)
            if problem:
                raise ScrapeError(problem)
            try:
                data = _parse_json(response.text)
            except ScrapeError as parse_error:
                log(f"  Attempt {attempt}: {parse_error}")
                if attempt == TRIES:
                    raise
                time.sleep(attempt * 3)
                continue
            people = [p for p in (clean_record(r) for r in data.get("alumni") or []) if p]
            next_url = _text(data.get("next_page_url"))
            if next_url:
                next_url = urljoin(url, next_url)
            return people, next_url
        except ScrapeError:
            raise
        except Exception as e:
            message = str(e).replace(os.getenv("GEMINI_API_KEY", "\0"), "***")
            log(f"  Gemini attempt {attempt} failed: {message[:300]}")
            if attempt == TRIES:
                raise ScrapeError(f"Gemini request failed ({MODEL}): {message[:300]}")
            time.sleep(attempt * 5)
    return [], None


# ==============================================================================
# Mode 2: Local Mode (requests + BeautifulSoup + Playwright + Chunked LLM)
# ==============================================================================
if BaseModel is not None:
    class AlumniRecord(BaseModel):
        name: str
        batch_year: Optional[str] = None
        company: Optional[str] = None
        role: Optional[str] = None
        department: Optional[str] = None
        skills: Optional[str] = None
        bio: Optional[str] = None
        location: Optional[str] = None
        profile_url: Optional[str] = None

    class AlumniBatch(BaseModel):
        alumni: List[AlumniRecord]
else:
    AlumniRecord = None
    AlumniBatch = None


def fetch_html(url: str, log: Callable = print) -> str:
    if requests is None or BeautifulSoup is None:
        raise ScrapeError("Local mode requires 'requests' and 'beautifulsoup4' to be installed.")

    html = ""
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code == 200:
            html = response.text
    except Exception as e:
        log(f"  (Requests failed: {e})")

    soup = BeautifulSoup(html, "html.parser")
    if len(soup.get_text(strip=True)) < 500:
        log("  Low static text detected; rendering with Playwright...")
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.goto(url, wait_until="networkidle", timeout=30000)
                    html = page.content()
                finally:
                    browser.close()
        except Exception as e:
            log(f"  (Playwright fallback unavailable: {e})")

    return html


def clean_text(html: str) -> str:
    if not html or BeautifulSoup is None:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
        tag.decompose()
    return soup.get_text("\n", strip=True)


def looks_like_login_page(text: str) -> bool:
    """True for a login/sign-up wall on any site (LinkedIn, Facebook, a portal...)."""
    start = text[:300].lower()
    if "linkedin" in start and ("sign up" in start or "sign in" in start):
        return True
    # A real directory page has lots of text; a login wall has very little.
    login_words = ("sign in", "log in", "login", "password")
    return len(text) < 1500 and any(w in start for w in login_words)


def split_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Cut text into pieces of about `size` characters, breaking on line ends."""
    chunks, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + len(line) + 1 > size:
            chunks.append(current)
            current = ""
        current += line + "\n"
    if current.strip():
        chunks.append(current)
    return chunks[:MAX_CHUNKS_PER_PAGE]


def from_llm(text: str, log: Callable = print, extra_instruction: str = "", tries: int = TRIES,
             timeout_ms: int = REQUEST_TIMEOUT_MS, strict: bool = False) -> list[dict]:
    """Ask Gemini to extract alumni. strict=True raises ScrapeError when Gemini fails, so the
    caller can tell "Gemini broke" apart from "Gemini found nobody" (default: return [])."""
    try:
        client = _client(timeout_ms)
    except ConfigError as e:
        if strict:
            raise
        log(f"  Error: {e}")
        return []

    from google.genai import types

    prompt = (
        "Extract one record for each alumnus or alumna listed in the text below, "
        "including the authors of testimonials or search result snippets. "
        "Do NOT include people who are only mentioned or thanked inside someone else's text "
        "(for example professors or guides). "
        "Use the job title and organisation printed under a person's name as the main source "
        "for role and company; only if none is printed, read that person's own testimonial or snippet. "
        "Never copy details from a different person's entry. "
        "role must be a real job title; if the person is not currently working, leave role empty. "
        "Fill batch_year and department only if the text states them for that same person. "
        "For skills, list 2 to 5 comma-separated technical or domain skills explicitly mentioned "
        "or directly implied by their role/testimonial (or null if unclear). "
        "For bio, write a 1-2 sentence summary only if they have a testimonial or about text. "
        "If a source/profile URL for that person is present in the text, put it in profile_url. "
        "Leave absent details as null. Do not guess or fabricate information.\n"
        f"{extra_instruction}\n\n{text}"
    )

    config_kwargs = {"response_mime_type": "application/json", "temperature": 0.0}
    if AlumniBatch is not None:
        config_kwargs["response_schema"] = AlumniBatch

    last_message = "unknown error"
    for attempt in range(1, max(1, tries) + 1):
        try:
            response = client.models.generate_content(
                model=FALLBACK_MODEL if (FALLBACK_MODEL and attempt % 2 == 0) else MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            data = _parse_json(response.text)
            return [p for p in (clean_record(r) for r in data.get("alumni", [])) if p]
        except Exception as e:
            last_message = str(e).replace(os.getenv("GEMINI_API_KEY", "\0"), "***")
            log(f"  Gemini attempt {attempt} failed: {last_message[:300]}")
            if attempt < tries:
                wait = attempt * 10
                log(f"  Retrying in {wait} seconds...")
                time.sleep(wait)
    if strict:
        raise ScrapeError(last_message[:200])
    return []


def looks_real(person: dict, text: str) -> bool:
    """Keep only people whose name actually appears on the page."""
    name = (person.get("name") or "").strip().lower()
    return bool(name) and name in text.lower()


def find_next_url(html: str, current_url: str) -> Optional[str]:
    if not html or BeautifulSoup is None:
        return None
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup.find_all(["a", "link"], href=True):
        rel = tag.get("rel") or []
        if "next" in [r.lower() for r in rel]:
            return urljoin(current_url, tag["href"])

    for a in soup.find_all("a", href=True):
        label = a.get_text(" ", strip=True).lower()
        if label in NEXT_WORDS and not a["href"].startswith(("#", "javascript:")):
            return urljoin(current_url, a["href"])

    return None


def scrape_page(url: str, log: Callable = print) -> tuple[list[dict], str]:
    """Local mode: get the alumni from ONE page. Returns (people, html)."""
    _client()  # raises a clear ConfigError now if the API key / package is missing
    html = fetch_html(url, log=log)

    text = clean_text(html)
    log(f"  Page text length: {len(text)} characters")
    if looks_like_login_page(text):
        log("  This looks like a login page, so there is no public data to scrape. Skipping.")
        return [], html

    people: list[dict] = []
    if len(text) > CHUNK_CHARS * MAX_CHUNKS_PER_PAGE:
        log(f"  Page is very long; only the first {MAX_CHUNKS_PER_PAGE} chunks are read.")
    for i, chunk in enumerate(split_text(text), start=1):
        log(f"  Sending chunk {i} to Gemini...")
        found = [p for p in from_llm(chunk, log=log) if looks_real(p, text)]
        log(f"  AI chunk {i}: extracted {len(found)} people")
        people = merge_people(people, found)

    return people, html


