"""GitHub Actions remote scraper dispatch & callback tests.
Uses a throw-away SQLite database, never alumni.db.  Run:  pytest -q"""
import os
import sqlite3
import sys
from unittest.mock import MagicMock

import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import admin as admin_module  # noqa: E402
import app as app_module  # noqa: E402
from bootstrap_db import EMPTY_SCHEMA  # noqa: E402

ADMIN = 3
CALLBACK_TOKEN = "super-secret-callback-token"


@pytest.fixture()
def path(tmp_path, monkeypatch):
    p = str(tmp_path / "gh.db")
    conn = sqlite3.connect(p)
    conn.executescript(EMPTY_SCHEMA)
    conn.execute(
        "INSERT INTO users (id, name, email, password_hash, role) VALUES (?,?,?,?,?)",
        (ADMIN, "Admin", "admin@example.com", generate_password_hash("password123"), "admin"),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(app_module, "DB_PATH", p)
    app_module.app.config.update(DATABASE=p, WTF_CSRF_ENABLED=True, TESTING=True)
    app_module.ensure_schema()
    monkeypatch.setenv("SCRAPER_CALLBACK_TOKEN", CALLBACK_TOKEN)
    return p


def client(uid=None):
    c = app_module.app.test_client()
    if uid:
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
    return c


def q(path, sql, args=()):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def insert_job(path, url="https://example.edu/alumni", status="running"):
    conn = sqlite3.connect(path)
    job_id = conn.execute(
        "INSERT INTO scrape_jobs (url, status) VALUES (?, ?)", (url, status)
    ).lastrowid
    conn.commit()
    conn.close()
    return job_id


def test_callback_rejects_missing_or_wrong_token(path):
    c = client()
    assert c.post("/admin/api/scrape-callback", json={"job_id": 1, "status": "done"}).status_code == 401
    assert c.post(
        "/admin/api/scrape-callback",
        headers={"Authorization": "Bearer wrong-token"},
        json={"job_id": 1, "status": "done"},
    ).status_code == 401


def test_callback_validates_payload(path):
    headers = {"Authorization": f"Bearer {CALLBACK_TOKEN}"}
    c = client()
    assert c.post("/admin/api/scrape-callback", headers=headers, json={"status": "done"}).status_code == 400
    assert c.post("/admin/api/scrape-callback", headers=headers, json={"job_id": "abc", "status": "done"}).status_code == 400
    assert c.post("/admin/api/scrape-callback", headers=headers, json={"job_id": 1, "status": "queued"}).status_code == 400


def test_callback_saves_pending_profiles_on_done_without_csrf(path):
    job_id = insert_job(path)
    payload = {
        "job_id": job_id,
        "status": "done",
        "pages": 2,
        "found": 2,
        "source_url": "https://example.edu/alumni",
        "alumni": [
            {
                "name": "Ada Lovelace",
                "company": "Analytical Engines",
                "role": "Software Engineer",
                "department": "CSE",
                "batch_year": "2020",
                "skills": "Python, Math",
            },
            {
                "name": "",  # invalid record should be skipped by clean_record
                "company": "Nowhere",
            },
        ],
    }
    resp = client().post(
        "/admin/api/scrape-callback",
        headers={"Authorization": f"Bearer {CALLBACK_TOKEN}"},
        json=payload,
    )
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "saved": 1}

    profiles = q(path, "SELECT name, company, job_role, verified FROM alumni_profiles")
    assert len(profiles) == 1
    assert profiles[0]["name"] == "Ada Lovelace"
    assert profiles[0]["verified"] == 0

    job = q(path, "SELECT status, pages, found, saved, finished_at FROM scrape_jobs WHERE id = ?", (job_id,))[0]
    assert job["status"] == "done"
    assert job["pages"] == 2
    assert job["found"] == 2
    assert job["saved"] == 1
    assert job["finished_at"] is not None


def test_callback_handles_failed(path):
    job_id = insert_job(path)
    resp = client().post(
        "/admin/api/scrape-callback",
        headers={"Authorization": f"Bearer {CALLBACK_TOKEN}"},
        json={
            "job_id": job_id,
            "status": "failed",
            "message": "Remote scrape failed: boom",
        },
    )
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "saved": 0}

    job = q(path, "SELECT status, message, finished_at FROM scrape_jobs WHERE id = ?", (job_id,))[0]
    assert job["status"] == "failed"
    assert job["message"] == "Remote scrape failed: boom"
    assert job["finished_at"] is not None


def test_dispatch_trigger_on_admin_scrape(path, monkeypatch):
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    monkeypatch.setenv("GITHUB_REPO", "owner/alumni-connect")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")

    mock_post = MagicMock()
    mock_post.return_value = MagicMock(status_code=204, text="")
    monkeypatch.setattr(admin_module.requests, "post", mock_post)

    mock_worker = MagicMock()
    monkeypatch.setattr(admin_module, "_start_worker", mock_worker)

    resp = client(ADMIN).post("/admin/scrape", data={"url": "https://example.edu/alumni"})
    assert resp.status_code == 302
    mock_worker.assert_not_called()
    mock_post.assert_called_once()

    job = q(path, "SELECT id, url, status FROM scrape_jobs")[0]
    assert job["status"] == "running"
    assert job["url"] == "https://example.edu/alumni"

    call_args, call_kwargs = mock_post.call_args
    assert call_args[0] == "https://api.github.com/repos/owner/alumni-connect/actions/workflows/scrape.yml/dispatches"
    assert call_kwargs["json"]["inputs"] == {"job_id": str(job["id"]), "target": "https://example.edu/alumni"}


def test_dispatch_failure_marks_job_failed(path, monkeypatch):
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    monkeypatch.setenv("GITHUB_REPO", "owner/alumni-connect")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")

    mock_post = MagicMock()
    mock_post.return_value = MagicMock(status_code=403, text="Forbidden")
    monkeypatch.setattr(admin_module.requests, "post", mock_post)

    c = client(ADMIN)
    resp = c.post("/admin/scrape", data={"url": "https://example.edu/alumni"}, follow_redirects=True)
    assert resp.status_code == 200
    assert b"Could not start remote scrape" in resp.data

    job = q(path, "SELECT status, message, finished_at FROM scrape_jobs")[0]
    assert job["status"] == "failed"
    assert "403" in job["message"]
    assert job["finished_at"] is not None
