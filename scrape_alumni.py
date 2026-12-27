"""Unified alumni scraper, university discovery (LinkedIn X-Ray),
and JSON/CSV bulk importer.

Modes for URL scraping:
  - auto (default): Gemini opens the URL first (URL context tool); when Gemini
    cannot read a page, it automatically falls back to local fetching
    (requests + BeautifulSoup + Playwright) and chunked Gemini extraction.
  - local: Local fetch (requests + BeautifulSoup + Playwright fallback) +
    chunked Gemini extraction.
  - gemini: Gemini-only mode for PythonAnywhere (server only talks to the
    Gemini API; never downloads the target website directly).

Usage:
  python scrape_alumni.py https://example.edu/alumni [https://another.edu/people ...]
  python scrape_alumni.py --local https://example.edu/alumni
  python scrape_alumni.py --gemini https://example.edu/alumni
  python scrape_alumni.py --xray "Anna University" --company "Google"
  python scrape_alumni.py --queue [--auto|--local|--gemini]

You can also set SCRAPE_MODE=auto|local|gemini and GEMINI_MODEL=... in .env.
The admin page uses run_job() below, so the website and CLI share the same code."""
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse
from scraper_common import (requests, DB_PATH, TABLE, DEFAULT_MODE, MAX_PAGES, XRAY_BATCH, XRAY_TRIES, XRAY_TIMEOUT_MS, JOBS_SCHEMA, ScrapeError, ConfigError, _plain_name, clean_record, merge_people, next_page_ok)
from scraper_fetch import (ask_gemini, clean_text, looks_like_login_page, from_llm, looks_real, find_next_url, scrape_page)
from alumni_filters import (_mentions_university, canonical_department, _extract_grad_year, _supported_department, _reject_reason, _count, _parse_linkedin_snippets_fallback)


def _link_key(link: str) -> str:
    """in.linkedin.com/in/x/?utm=1 and www.linkedin.com/in/x are the same profile."""
    link = link.split("?")[0].split("#")[0].rstrip("/").lower()
    return re.sub(r"^https?://[a-z]{2,3}\.linkedin\.com", "https://www.linkedin.com", link)


def _fmt_elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, rem = divmod(int(round(seconds)), 60)
    return f"{mins}m {rem}s"


# Broad job words so this works for any field. Override with XRAY_ROLES="Doctor,Lawyer,..." in .env.
_DEFAULT_ROLE_QUERIES = [r.strip() for r in os.getenv("XRAY_ROLES", "").split(",") if r.strip()] or [
    "Engineer",
    "Manager",
    "Analyst",
    "Consultant",
    "Developer",
]


def xray_search_alumni(
    university: str,
    department: Optional[str] = None,
    company: Optional[str] = None,
    num_results: int = 10,
    pages: int = 3,
    db_path: str = DB_PATH,
    log: Callable = print,
    out_file: Optional[str] = None,
) -> dict:
    """Query Serper (google.serper.dev) with num=10 (required by Serper free plan for site: queries).
    When no department/company is specified, spreads pages across common alumni job titles to find
    working graduates instead of university staff/students."""
    if requests is None:
        raise ConfigError("The 'requests' package is not installed.")

    serper_key = os.getenv("SERPER_API_KEY")
    if not serper_key:
        raise ConfigError(
            "SERPER_API_KEY is not set in .env. Get 2,500 free queries at https://serper.dev "
            "and add SERPER_API_KEY=... to your .env file."
        )

    started = time.monotonic()
    pages = max(1, min(5, int(pages or 1)))
    # Serper's free plan rejects num > 10 on site: queries with HTTP 400.
    per_page = max(1, min(10, int(num_results or 10)))
    univ_clean = university.strip()

    # Words to leave OUT of the Google search, so students and faculty do not fill the 10 results.
    # Change with XRAY_EXCLUDE=student,professor in .env (set it to nothing to turn this off).
    exclude = "".join(f" -{w.strip()}" for w in os.getenv("XRAY_EXCLUDE", "student,professor,lecturer").split(",") if w.strip())
    # The "names the exact school" check needs a full name; an acronym like MSRUAS cannot be checked
    check_school = len(re.findall(r"[A-Za-z]+", univ_clean)) >= 3

    # Build a list of (query_str, page_num) requests to execute
    plan: list[tuple[str, int]] = []
    if department or company:
        base_parts = ["site:linkedin.com/in", f'"{univ_clean}"']
        if department:
            base_parts.append(department.strip())
        if company:
            base_parts.append(company.strip())
        base_q = " ".join(base_parts) + exclude
        plan = [(base_q, p) for p in range(1, pages + 1)]
    else:
        # Spread across distinct working-alumni role queries (10 results each, page 1)
        for role_kw in _DEFAULT_ROLE_QUERIES[:pages]:
            plan.append((f'site:linkedin.com/in "{univ_clean}" {role_kw}{exclude}', 1))

    all_items: list[dict] = []
    off_target = 0
    seen_links: set[str] = set()
    pages_fetched = 0

    # Step 1: Fetch all Serper pages quickly (~2s total)
    for idx, (query, page_num) in enumerate(plan, start=1):
        log(f"  Serper X-Ray {idx}/{len(plan)}: {query} (page {page_num}, num={per_page})")
        try:
            resp = requests.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
                json={"q": query, "num": per_page, "page": page_num},
                timeout=15,
            )
        except Exception as e:
            if idx == 1:
                raise ScrapeError(f"Serper search request failed: {e}")
            log(f"  Request {idx} failed ({e}); stopping.")
            break

        if resp.status_code != 200:
            if idx == 1:
                raise ScrapeError(f"Serper API HTTP {resp.status_code}: {resp.text[:200]}")
            log(f"  Request {idx} HTTP {resp.status_code}; stopping.")
            break

        items = resp.json().get("organic", [])
        if not items:
            continue
        pages_fetched += 1
        for item in items:
            link = (item.get("link") or "").strip()
            if check_school and not _mentions_university(f"{item.get('title', '')} {item.get('snippet', '')}", univ_clean):
                off_target += 1
                continue
            if link and _link_key(link) not in seen_links:
                seen_links.add(_link_key(link))
                all_items.append(item)
        if idx < len(plan):
            time.sleep(0.3)

    if off_target:
        log(f"  Skipped {off_target} results that do not name {univ_clean} (probably a different school).")

    # Step 2: Parse & filter. Gemini gets small batches (a 50-snippet request is slow and can time
    # out). If Gemini fails on a batch, that batch uses the local parser and Gemini is switched off
    # for the rest of this search, so a broken Gemini never makes the job wait minutes.
    all_people: list[dict] = []
    if all_items:
        n_batches = (len(all_items) + XRAY_BATCH - 1) // XRAY_BATCH
        log(f"  Fetched {len(all_items)} unique LinkedIn results across {pages_fetched} search(es). Extracting alumni...")
        snippet_by_key = {_link_key(i.get("link") or ""): (i.get("snippet") or "") for i in all_items}
        gemini_ok = True
        for b in range(n_batches):
            batch = all_items[b * XRAY_BATCH:(b + 1) * XRAY_BATCH]
            batch_text = "\n\n---\n\n".join(
                f"Title: {i.get('title', '')}\nURL: {i.get('link', '')}\nSnippet: {i.get('snippet', '')}" for i in batch
            )
            people = None
            stats: dict = {}
            if gemini_ok:
                try:
                    returned = [
                        p for p in from_llm(
                            batch_text,
                            log=log,
                            tries=XRAY_TRIES,
                            timeout_ms=XRAY_TIMEOUT_MS,
                            strict=True,
                            extra_instruction=(
                                f"Each block is a LinkedIn search snippet for alumni of '{univ_clean}'. "
                                "ONLY include graduated alumni currently working at an external company. "
                                "SKIP current students ('Student at ...', '4th year', 'pursuing ...'), university "
                                "faculty/professors/staff/vice-chancellors, and official college/department/club pages. "
                                "company = the CURRENT employer named in the headline or the 'Experience:' line; "
                                "role = the current job title only. Set bio to null. "
                                "Copy the exact URL into profile_url."
                            ),
                        )
                    ]
                    people = []
                    for p in returned:
                        if not looks_real(p, batch_text):
                            _count(stats, "name not in the snippet")
                            continue
                        reason = _reject_reason(p, univ_clean, snippet_by_key.get(_link_key(p.get("profile_url") or ""), ""))
                        if reason:
                            _count(stats, reason)
                        else:
                            people.append(p)
                except ScrapeError as e:
                    log(f"  Batch {b + 1}/{n_batches}: Gemini failed ({str(e)[:120]}). Using the local parser from here on.")
                    gemini_ok = False
            used_gemini = people is not None
            if people is None:
                people = _parse_linkedin_snippets_fallback(batch, univ_clean, default_dept=department, stats=stats)
            else:
                for p in people:  # keep the search snippet as evidence for the admin reviewing it
                    snippet = snippet_by_key.get(_link_key(p.get("profile_url") or ""), "")
                    p["bio"] = p.get("bio") or (snippet[:280] or None)
                    p["department"] = _supported_department(p.get("department"), snippet, department)
                    year = str(p.get("batch_year") or "")
                    if not (year and year in snippet):
                        p["batch_year"] = _extract_grad_year(snippet)
            all_people = merge_people(all_people, people)
            other = len(batch) - len(people) - sum(stats.values())
            if other > 0:
                stats["left out by Gemini (not an alumnus, or unclear)" if used_gemini else "unreadable result"] = other
            why = "; skipped: " + ", ".join(f"{n} {r}" for r, n in stats.items()) if stats else ""
            log(f"  Batch {b + 1}/{n_batches}: kept {len(people)} of {len(batch)} results "
                f"({'Gemini' if used_gemini else 'local parser'}){why}.")

    if out_file:
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"university": univ_clean, "alumni": all_people}, f, indent=2)
        elapsed = time.monotonic() - started
        log(f"Exported {len(all_people)} alumni to {out_file} in {_fmt_elapsed(elapsed)}")
        return {"pages": pages_fetched, "found": len(all_people), "saved": 0, "elapsed_s": round(elapsed, 2)}

    saved = save(all_people, f"xray:{univ_clean}", db_path=db_path)
    elapsed = time.monotonic() - started
    log(f"Done in {_fmt_elapsed(elapsed)}: ran {pages_fetched} query(ies), found {len(all_people)} alumni, saved {saved} new.")
    return {"pages": pages_fetched, "found": len(all_people), "saved": saved, "elapsed_s": round(elapsed, 2)}


# ==============================================================================
# Database Storage & JSON/CSV Bulk Import
# ==============================================================================
def _suppressed_names(conn) -> set:
    """Names of people who asked to be removed (table filled by privacy.py). They are never added again."""
    try:
        return {r[0] for r in conn.execute("SELECT name_key FROM suppressed_people")}
    except sqlite3.OperationalError:          # table not created yet
        return set()


def save(people: list[dict], source_url: str, db_path: str = DB_PATH) -> int:
    added = 0
    with closing(sqlite3.connect(db_path, timeout=30)) as conn:
        existing_rows = conn.execute(
            f"SELECT name, batch_year, source_url FROM {TABLE}"
        ).fetchall()
        seen_pairs = {(_plain_name(r[0]), r[1]) for r in existing_rows}
        # Labels like "admin_upload" are shared by every row, so only real links count here.
        seen_urls = {(_plain_name(r[0]), r[2]) for r in existing_rows if r[2] and str(r[2]).startswith("http")}

        suppressed = _suppressed_names(conn)
        for p in merge_people([], people):       # drops repeats within the same batch
            plain = _plain_name(p["name"])
            if plain in suppressed:              # asked to be removed: skip
                continue
            match = re.search(r"\d{4}", str(p.get("batch_year") or ""))
            year = int(match.group()) if match else None
            row_source = p.get("source_url") or p.get("profile_url") or source_url

            if (plain, row_source) in seen_urls or (plain, year) in seen_pairs:
                continue
            if row_source.startswith("http"):
                seen_urls.add((plain, row_source))
            seen_pairs.add((plain, year))

            filled = sum(bool(p.get(k)) for k in ("role", "company", "department", "batch_year", "skills"))
            conf = round(min(0.98, 0.40 + 0.12 * filled), 2)
            conn.execute(
                f"INSERT INTO {TABLE} "
                "(name, company, job_role, department, batch_year, skills, bio, source_url, "
                "raw_designation, match_confidence, verified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                (p["name"], p.get("company"), p.get("role"), canonical_department(p.get("department")),
                 year, p.get("skills"), p.get("bio"), row_source, p.get("role"), conf),
            )
            added += 1
        conn.commit()
    return added


def import_from_file_content(
    raw_bytes: bytes,
    filename: str,
    db_path: str = DB_PATH,
    source_label: str = "admin_upload",
) -> tuple[int, int]:
    """Parse a JSON or CSV upload and save records into alumni_profiles. Returns (added, skipped)."""
    text = raw_bytes.decode("utf-8-sig")
    ext = os.path.splitext(filename.lower())[1]

    if ext == ".json":
        payload = json.loads(text)
        if isinstance(payload, dict):
            raw_records = payload.get("alumni", [])
        elif isinstance(payload, list):
            raw_records = payload
        else:
            raise ValueError("JSON must be a list of alumni objects or {'alumni': [...]}.")
    elif ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        raw_records = [
            {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
            for row in reader
        ]
    else:
        raise ValueError("Unsupported file type. Upload a .json or .csv file.")

    cleaned = [p for p in (clean_record(r) for r in raw_records) if p]
    added = save(cleaned, source_label, db_path=db_path)
    skipped = max(0, len(raw_records) - added)
    return added, skipped


# ==============================================================================
# Unified Scraper (Auto / Gemini-only / Local)
# ==============================================================================
def _resolve_mode(mode: Optional[str] = None) -> str:
    m = (mode or os.getenv("SCRAPE_MODE", DEFAULT_MODE) or "auto").strip().lower()
    if m not in ("auto", "gemini", "local"):
        return "auto"
    return m


def _scrape_one_page(url: str, mode: str, log: Callable = print) -> tuple[list[dict], Optional[str]]:
    if mode == "local":
        people, html = scrape_page(url, log=log)
        return people, find_next_url(html, url)

    if mode == "gemini":
        return ask_gemini(url, log=log)

    try:
        return ask_gemini(url, log=log)
    except ConfigError:
        raise
    except ScrapeError as gemini_error:
        log(f"  {gemini_error} Falling back to local fetch...")
        try:
            local_people, html = scrape_page(url, log=log)
        except Exception as local_err:
            log(f"  Local fallback failed: {local_err}")
            raise gemini_error

        text = clean_text(html)
        if not text or looks_like_login_page(text):
            raise gemini_error

        return local_people, find_next_url(html, url)


def scrape(
    start_url: str,
    db_path: str = DB_PATH,
    log: Callable = print,
    mode: Optional[str] = None,
    out_file: Optional[str] = None,
) -> dict:
    """Scrape one site (following 'next' links). Returns {"pages", "found", "saved"}."""
    resolved_mode = _resolve_mode(mode)
    log(f"Scraping {start_url} (mode: {resolved_mode})")
    url, visited = start_url, set()
    pages = found = saved = 0
    all_people: list[dict] = []

    for page_number in range(1, MAX_PAGES + 1):
        if url in visited:
            break
        visited.add(url)
        log(f" Page {page_number}: {url}")
        try:
            people, next_url = _scrape_one_page(url, resolved_mode, log=log)
        except ScrapeError:
            if page_number == 1:
                raise
            log("  Could not read this page; stopping here.")
            break

        pages += 1
        found += len(people)
        if not people:
            break

        all_people = merge_people(all_people, people)
        if not out_file:
            new = save(people, url, db_path)
            saved += new
            log(f"  Found {len(people)} people, saved {new} new rows")

        if not next_page_ok(next_url, start_url, visited):
            break

        url = next_url
        time.sleep(1)

    if out_file:
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"source_url": start_url, "alumni": all_people}, f, indent=2)
        log(f"Exported {len(all_people)} records to {out_file}")
    else:
        log(f"Done. {saved} new rows saved to {db_path}")
    return {"pages": pages, "found": found, "saved": saved}


# ==============================================================================
# Jobs Queued from the Admin Page (URL scrape, Discover, and X-Ray)
# ==============================================================================
def ensure_jobs_table(db_path: str = DB_PATH) -> None:
    with closing(sqlite3.connect(db_path, timeout=30)) as conn:
        conn.executescript(JOBS_SCHEMA)
        conn.commit()


def _finish(db_path: str, job_id: int, status: str, message: str, result: Optional[dict] = None) -> None:
    result = result or {}
    with closing(sqlite3.connect(db_path, timeout=30)) as conn, conn:
        conn.execute(
            "UPDATE scrape_jobs SET status = ?, message = ?, pages = ?, found = ?, saved = ?, "
            "finished_at = datetime('now') WHERE id = ?",
            (status, message[:500], result.get("pages", 0), result.get("found", 0),
             result.get("saved", 0), job_id))


def run_job(job_id: int, db_path: str = DB_PATH, mode: Optional[str] = None) -> None:
    """Run one queued job (http/https URL or xray://). Safe to call twice."""
    with closing(sqlite3.connect(db_path, timeout=30)) as conn, conn:
        claimed = conn.execute(
            "UPDATE scrape_jobs SET status = 'running' WHERE id = ? AND status = 'queued'",
            (job_id,)).rowcount
        row = conn.execute("SELECT url FROM scrape_jobs WHERE id = ?", (job_id,)).fetchone()
    if not claimed or not row:
        return

    target = row[0]
    started = time.monotonic()
    try:
        if target.startswith("discover://"):
            raise ScrapeError("Google Search discovery was removed. Use the LinkedIn X-Ray method instead.")
        if target.startswith("xray://"):
            parsed = urlparse(target)
            params = parse_qs(parsed.query)
            university = (params.get("university") or [""])[0]
            department = (params.get("department") or [None])[0]
            company = (params.get("company") or [None])[0]
            try:
                req_pages = max(1, min(5, int((params.get("pages") or ["3"])[0])))
            except ValueError:
                req_pages = 3
            result = xray_search_alumni(
                university, department=department, company=company, pages=req_pages, db_path=db_path
            )
            elapsed_str = _fmt_elapsed(time.monotonic() - started)
            if not result["found"]:
                message = f"No alumni found for '{university}' ({elapsed_str})."
            else:
                message = (
                    f"Searched {result['pages']} page(s), found {result['found']} alumni for '{university}', "
                    f"saved {result['saved']} new ({elapsed_str})."
                )
                if not result["saved"]:
                    message += " They were already in the database."
        else:
            result = scrape(target, db_path, mode=mode)
            elapsed_str = _fmt_elapsed(time.monotonic() - started)
            if not result["found"]:
                message = f"Read the page but found no alumni on it ({elapsed_str})."
            else:
                message = (
                    f"Read {result['pages']} page(s), found {result['found']}, "
                    f"saved {result['saved']} new ({elapsed_str})."
                )
                if not result["saved"]:
                    message += " They were already in the database."
        _finish(db_path, job_id, "done", message, result)
    except ScrapeError as e:
        _finish(db_path, job_id, "failed", str(e))
    except Exception as e:
        _finish(db_path, job_id, "failed", f"Unexpected error: {e}")


def run_queue(db_path: str = DB_PATH, mode: Optional[str] = None) -> int:
    """Run every queued job, oldest first (use this from a PythonAnywhere scheduled task)."""
    ensure_jobs_table(db_path)
    done = 0
    while True:
        with closing(sqlite3.connect(db_path, timeout=30)) as conn:
            row = conn.execute(
                "SELECT id FROM scrape_jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return done
        run_job(row[0], db_path, mode=mode)
        done += 1


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Scrape or discover alumni into alumni.db.")
    parser.add_argument("urls", nargs="*", help="Alumni directory / people-page URLs to scrape (any university or company site)")
    parser.add_argument("--auto", action="store_const", const="auto", dest="mode")
    parser.add_argument("--local", action="store_const", const="local", dest="mode")
    parser.add_argument("--gemini", action="store_const", const="gemini", dest="mode")
    parser.add_argument("--queue", action="store_true", help="Run all queued jobs in scrape_jobs")
    parser.add_argument("--xray", help="Discover alumni by university name (LinkedIn X-Ray CSE)")
    parser.add_argument("--dept", help="Optional department filter for --xray")
    parser.add_argument("--company", help="Optional company filter for --xray")
    parser.add_argument("--pages", type=int, default=3, help="Searches to run for --xray (1-5, 10 results each)")
    parser.add_argument("--out", help="Export scraped/discovered records to a JSON file instead of DB")
    args = parser.parse_args()
    if args.out and len(args.urls) > 1:
        parser.error("--out works with one URL at a time (each URL would overwrite the same file).")

    if args.xray:
        res = xray_search_alumni(
            args.xray, department=args.dept, company=args.company, pages=args.pages, out_file=args.out
        )
        print(f"Summary: {res} (time taken: {_fmt_elapsed(res['elapsed_s'])})")
        sys.exit(0)
    if args.queue:
        print(f"Ran {run_queue(mode=args.mode)} queued job(s).")
        sys.exit(0)
    if not args.urls:
        parser.print_help()
        sys.exit(1)

    for u in args.urls:
        try:
            scrape(u, mode=args.mode, out_file=args.out)
        except Exception as e:
            print(f"  Failed: {e}")