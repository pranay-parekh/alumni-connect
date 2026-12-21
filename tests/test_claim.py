"""Claiming a scraped profile must send it back to admin review (impersonation fix).
Uses a throw-away database, never your real alumni.db.  Run:  pytest -q"""
import os
import sqlite3
import sys

import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as app_module  # noqa: E402
from bootstrap_db import EMPTY_SCHEMA  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    conn = sqlite3.connect(path)
    conn.executescript(EMPTY_SCHEMA)
    conn.executemany("INSERT INTO users (id, name, email, password_hash, role) VALUES (?,?,?,?,?)",
                     [(1, "Real Alumnus", "alum@example.com", generate_password_hash("password123"), "alumni")])
    conn.executemany("INSERT INTO alumni_profiles (id, name, company, job_role, verified) VALUES (?,?,?,?,?)",
                     [(10, "Real Alumnus", "Acme", "Engineer", 1),      # approved, unclaimed
                      (11, "Real Alumnus Rejected", "Acme", "Engineer", -1)])   # rejected earlier
    conn.commit()
    conn.close()
    monkeypatch.setattr(app_module, "DB_PATH", path)
    app_module.app.config.update(DATABASE=path, WTF_CSRF_ENABLED=False, TESTING=True)
    app_module.ensure_schema()
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True
    return c, path


def row(path, pid):
    conn = sqlite3.connect(path)
    r = conn.execute("SELECT user_id, verified FROM alumni_profiles WHERE id = ?", (pid,)).fetchone()
    conn.close()
    return r


def test_claiming_an_approved_profile_resets_it_to_pending(client):
    c, path = client
    c.post("/claim", data={"alumni_id": "10"})
    assert row(path, 10) == (1, 0)          # linked to the account, hidden until an admin re-approves


def test_a_rejected_profile_cannot_be_claimed(client):
    c, path = client
    c.post("/claim", data={"alumni_id": "11"})
    assert row(path, 11) == (None, -1)      # still unclaimed and still rejected


def _client_as(uid):
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    return c


def test_unapproved_claimant_cannot_read_or_answer_requests(client):
    c, path = client
    conn = sqlite3.connect(path)
    pw = generate_password_hash("password123")
    conn.executemany("INSERT INTO users (id, name, email, password_hash, role) VALUES (?,?,?,?,?)", [
        (2, "Student", "stu@example.com", pw, "student"),
        (3, "Admin", "admin@example.com", pw, "admin"),
    ])
    conn.execute("INSERT INTO mentorship_requests (id, student_id, alumni_id, message) VALUES (1, 2, 10, 'Private note')")
    conn.commit()
    conn.close()

    # Fake alumni claims approved profile #10 -> verified resets to 0
    c.post("/claim", data={"alumni_id": "10"})
    assert row(path, 10) == (1, 0)

    # Unapproved claimant cannot view or respond to the student's request
    req_page = c.get("/requests", follow_redirects=True)
    assert b"Private note" not in req_page.data
    assert b"approved profile" in req_page.data

    res = c.post("/requests/1/respond", data={"action": "accept"})
    assert res.status_code == 403
    conn = sqlite3.connect(path)
    status = conn.execute("SELECT status FROM mentorship_requests WHERE id = 1").fetchone()[0]
    conn.close()
    assert status == "pending"

    # Admin sees claimant's email before deciding whether to approve
    admin = _client_as(3)
    dash = admin.get("/admin/?view=pending").get_data(as_text=True)
    assert "alum@example.com" in dash
    edit_page = admin.get("/admin/10/edit?view=pending").get_data(as_text=True)
    assert "alum@example.com" in edit_page


def test_claim_form_enforces_length_limits_and_year_range(client):
    c, path = client
    c.post("/claim", data={"alumni_id": "10"})
    res = c.post("/claim", data={"company": "A" * 121, "batch_year": "2020"}, follow_redirects=True)
    assert b"too long" in res.data
    res_year = c.post("/claim", data={"company": "Acme", "batch_year": "1800"}, follow_redirects=True)
    assert b"4-digit year" in res_year.data
    conn = sqlite3.connect(path)
    company, batch_year = conn.execute("SELECT company, batch_year FROM alumni_profiles WHERE id = 10").fetchone()
    conn.close()
    assert company == "Acme" and batch_year is None


def test_duplicate_mentorship_request_is_blocked_by_unique_index(client):
    _, path = client
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO users (id, name, email, password_hash, role) VALUES (2, 'Stu', 's@example.com', ?, 'student')",
                 (generate_password_hash("password123"),))
    conn.commit()
    conn.close()
    stu = _client_as(2)
    stu.post("/alumni/10/request", data={"message": "Hello"})
    stu.post("/alumni/10/request", data={"message": "Hello again"})
    conn = sqlite3.connect(path)
    count = conn.execute("SELECT COUNT(*) FROM mentorship_requests WHERE student_id = 2 AND alumni_id = 10").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO mentorship_requests (student_id, alumni_id, message) VALUES (2, 10, 'Dup')")
    conn.close()
    assert count == 1


def test_safe_next_rejects_backslash_and_control_chars():
    assert app_module.safe_next("/requests") == "/requests"
    assert app_module.safe_next("//evil.com") is None
    assert app_module.safe_next("/\\evil.com") is None
    assert app_module.safe_next("/foo\r\nbar") is None
    assert app_module.safe_next("/foo\tbar") is None


def test_admin_edit_blocks_javascript_source_url(client):
    _, path = client
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO users (id, name, email, password_hash, role) VALUES (3, 'Admin', 'a@example.com', ?, 'admin')",
                 (generate_password_hash("password123"),))
    conn.execute("UPDATE alumni_profiles SET source_url = 'javascript:alert(1)' WHERE id = 10")
    conn.commit()
    conn.close()
    html = _client_as(3).get("/admin/10/edit?view=approved").get_data(as_text=True)
    assert 'href="javascript:alert(1)"' not in html
    assert "javascript:alert(1)" in html
