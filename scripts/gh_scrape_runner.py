"""Run one Alumni Connect scrape/X-Ray job on GitHub Actions and POST results back."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scrape_alumni


def post_callback(payload: dict) -> None:
    base_url = os.environ["APP_BASE_URL"].strip().rstrip("/")
    token = os.environ["SCRAPER_CALLBACK_TOKEN"].strip()
    resp = requests.post(
        f"{base_url}/admin/api/scrape-callback",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
        timeout=60,
    )
    resp.raise_for_status()
    print("Callback response:", resp.text)


def main() -> None:
    job_id = int(os.environ["JOB_ID"])
    target = os.environ["TARGET_URL"].strip()
    out_file = "scraped_output.json"

    try:
        if target.startswith("xray://"):
            params = parse_qs(urlparse(target).query)
            university = (params.get("university") or [""])[0]
            department = (params.get("department") or [None])[0]
            company = (params.get("company") or [None])[0]
            pages = max(1, min(5, int((params.get("pages") or ["3"])[0])))
            res = scrape_alumni.xray_search_alumni(
                university, department=department, company=company, pages=pages, out_file=out_file
            )
            source_url = target
        else:
            res = scrape_alumni.scrape(target, out_file=out_file)
            source_url = target

        alumni = []
        if os.path.exists(out_file):
            with open(out_file, "r", encoding="utf-8") as f:
                alumni = json.load(f).get("alumni", [])

        post_callback({
            "job_id": job_id,
            "status": "done",
            "pages": res.get("pages", 0),
            "found": res.get("found", len(alumni)),
            "source_url": source_url,
            "alumni": alumni,
        })
    except Exception as exc:
        try:
            post_callback({
                "job_id": job_id,
                "status": "failed",
                "message": f"Remote scrape failed: {exc}",
            })
        except Exception as cb_exc:
            print(f"Failed to send failure callback: {cb_exc}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
