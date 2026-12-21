"""Privacy features. Every test uses a throw-away database, never your real alumni.db.  Run:  pytest -q"""
import json
import os
import sqlite3
import sys

import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as app_module  # noqa: E402
import rate_limit  # noqa: E402
import scrape_alumni  # noqa: E402
from bootstrap_db import EMPTY_SCHEMA  # noqa: E402

ALUMNA, STUDENT, ADMIN = 1, 2, 3


@pytest.fixture()
def path(tmp_path, monkeypatch):
    p = str(tmp_path / "t.db")
    conn = sqlite3.connect(p)
    conn.executescript(EMPTY_SCHEMA)
    pw = generate_password_hash("password123")
    conn.executemany("INSERT INTO users (id, name, email, password_hash, role) VALUES (?,?,?,?,?)", [
        (ALUMNA, "Alumna One", "alum@example.com", pw, "alumni"),
        (STUDENT, "Student Two", "stu@example.com", pw, "student"),
        (ADMIN, "Admin", "admin@example.com", pw, "admin")])
    conn.executemany(
        "INSERT INTO alumni_profiles (id, user_id, name, company, job_role, department, batch_year, skills, verified) "
        "VALUES (?,?,?,?,?,?,?,?,?)", [
            (10, ALUMNA, "Alumna One", "Acme", "Data Analyst", "Computer Science and Engineering", 2022, "Python, SQL", 1),
            (11, None, "Scraped Person", "Initech", "Engineer", "Mechanical", 2020, "CAD", 1)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(app_module, "DB_PATH", p)
    app_module.app.config.update(DATABASE=p, WTF_CSRF_ENABLED=False, TESTING=True)
    rate_limit.reset_all()
    app_module.ensure_schema()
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


def test_migration_adds_columns_and_is_repeatable(path):
    app_module.ensure_schema()                      # second run must not fail or duplicate anything
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(alumni)")}
    assert {"profile_hidden", "open_to_mentoring"} <= cols
    row = q(path, "SELECT open_to_mentoring, profile_hidden FROM alumni WHERE id = 10")[0]
    assert (row[0], row[1]) == (1, 0)               # existing rows start open and visible


def test_hidden_profile_disappears_from_search_and_profile_page(path):
    assert b"Alumna One" in client().get("/").data
    client(ALUMNA).post("/privacy/settings", data={"open_to_mentoring": "1", "profile_hidden": "1"})
    page = client().get("/").data
    assert b"Alumna One" not in page and b"Scraped Person" in page
    assert client().get("/alumni/10").status_code == 404
    assert client(ALUMNA).get("/alumni/10").status_code == 200      # the owner still sees it
    assert client(ADMIN).get("/alumni/10").status_code == 200       # and so does an admin


def test_paused_alumnus_cannot_be_contacted_or_recommended(path):
    student = client(STUDENT)
    student.post("/recommend", data={"skills": "Python, SQL", "interests": "data analyst", "branch": "CSE"})
    assert b"Alumna One" in student.get("/recommend").data         # control: visible while open
    client(ALUMNA).post("/privacy/settings", data={"profile_hidden": ""})   # open box unticked = paused
    assert b"Alumna One" not in student.get("/recommend").data
    student.post("/alumni/10/request", data={"message": "Hello, may I ask for advice?"})
    assert q(path, "SELECT COUNT(*) FROM mentorship_requests")[0][0] == 0


def test_removal_request_hides_at_once_and_decline_restores(path):
    anon = client()
    anon.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "Scraped Person",
                                       "requester_email": "sp@example.com"})
    assert q(path, "SELECT profile_hidden FROM alumni_profiles WHERE id = 11")[0][0] == 1
    assert anon.get("/alumni/11").status_code == 404
    rid = q(path, "SELECT id FROM removal_requests")[0][0]
    client(ADMIN).post(f"/privacy/admin/removals/{rid}", data={"action": "decline"})
    assert q(path, "SELECT profile_hidden FROM alumni_profiles WHERE id = 11")[0][0] == 0
    assert anon.get("/alumni/11").status_code == 200


def test_erase_wipes_data_and_scraper_cannot_add_the_person_back(path):
    assert hasattr(scrape_alumni, "_suppressed_names"), "apply scrape_alumni_suppression.patch first"
    client().post("/privacy/remove", data={"alumni_id": "11", "requester_name": "Scraped Person",
                                           "requester_email": "sp@example.com"})
    rid = q(path, "SELECT id FROM removal_requests")[0][0]
    client(ADMIN).post(f"/privacy/admin/removals/{rid}", data={"action": "erase"})
    row = q(path, "SELECT name, company, job_role, skills, source_url, verified FROM alumni_profiles WHERE id = 11")[0]
    assert row["name"] == "[removed]" and row["company"] is None and row["skills"] is None and row["verified"] == -1
    assert q(path, "SELECT status FROM removal_requests WHERE id = ?", (rid,))[0][0] == "erased"
    added = scrape_alumni.save([{"name": "Dr. Scraped Person", "role": "Engineer"}], "http://example.com", db_path=path)
    assert added == 0                                               # title ("Dr.") ignored, still blocked


def test_only_admins_can_use_the_removal_queue(path):
    assert client(STUDENT).get("/privacy/admin/removals").status_code in (302, 403)
    assert client().get("/privacy/admin/removals").status_code in (302, 401, 403)
    assert client(ADMIN).get("/privacy/admin/removals").status_code == 200


def test_export_contains_only_the_users_own_data(path):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO mentorship_requests (student_id, alumni_id, message) VALUES (?, 10, 'Hi there')", (STUDENT,))
    conn.commit()
    conn.close()
    mine = client(STUDENT).get("/privacy/export")
    data = json.loads(mine.data)
    assert data["account"]["email"] == "stu@example.com" and data["requests_sent"][0]["message"] == "Hi there"
    assert b"alum@example.com" not in mine.data and b"password" not in mine.data
    theirs = json.loads(client(ALUMNA).get("/privacy/export").data)
    assert theirs["requests_received"][0]["student"] == "Student Two"
    assert b"stu@example.com" not in client(ALUMNA).get("/privacy/export").data   # student's email stays private


def test_delete_account_needs_the_right_password(path):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO mentorship_requests (student_id, alumni_id, message) VALUES (?, 10, 'Hi there')", (STUDENT,))
    conn.commit()
    conn.close()
    c = client(STUDENT)
    c.post("/privacy/delete-account", data={"password": "wrong-password", "confirm": "1"})
    assert q(path, "SELECT COUNT(*) FROM users WHERE id = ?", (STUDENT,))[0][0] == 1
    c.post("/privacy/delete-account", data={"password": "password123", "confirm": "1"})
    assert q(path, "SELECT COUNT(*) FROM users WHERE id = ?", (STUDENT,))[0][0] == 0
    assert q(path, "SELECT COUNT(*) FROM mentorship_requests")[0][0] == 0


def test_deleting_an_alumni_account_erases_the_profile(path):
    client(ALUMNA).post("/privacy/delete-account", data={"password": "password123", "confirm": "1"})
    row = q(path, "SELECT name, company, user_id, verified FROM alumni_profiles WHERE id = 10")[0]
    assert (row["name"], row["company"], row["user_id"], row["verified"]) == ("[removed]", None, None, -1)
    assert q(path, "SELECT COUNT(*) FROM suppressed_people WHERE name_key = 'alumna one'")[0][0] == 1
    assert b"Alumna One" not in client().get("/").data


def test_admin_cannot_delete_their_account_here(path):
    client(ADMIN).post("/privacy/delete-account", data={"password": "password123", "confirm": "1"})
    assert q(path, "SELECT COUNT(*) FROM users WHERE id = ?", (ADMIN,))[0][0] == 1


def test_registration_requires_the_privacy_box(path):
    form = {"role": "student", "name": "New Student", "email": "new@example.com",
            "password": "password123", "confirm_password": "password123"}
    client().post("/register", data=form)
    assert q(path, "SELECT COUNT(*) FROM users WHERE email = 'new@example.com'")[0][0] == 0
    client().post("/register", data={**form, "agree_privacy": "1"})
    assert q(path, "SELECT COUNT(*) FROM users WHERE email = 'new@example.com'")[0][0] == 1


def test_removal_form_validates_and_limits_spam(path):
    c = client()
    c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "X", "requester_email": "not-an-email"})
    assert q(path, "SELECT COUNT(*) FROM removal_requests")[0][0] == 0
    for _ in range(2):                                                      # same email + profile twice
        c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "X", "requester_email": "x@example.com"})
    assert q(path, "SELECT COUNT(*) FROM removal_requests")[0][0] == 1


def test_login_rate_limits_failed_attempts_and_clears_on_success(path):
    c = client()
    for _ in range(app_module.LOGIN_MAX_ATTEMPTS):
        res = c.post("/login", data={"email": "stu@example.com", "password": "wrong"})
        assert res.status_code == 200
    blocked = c.post("/login", data={"email": "stu@example.com", "password": "wrong"})
    assert blocked.status_code == 429
    assert b"Too many failed login attempts" in blocked.data
    rate_limit.reset_all()
    ok = c.post("/login", data={"email": "stu@example.com", "password": "password123"})
    assert ok.status_code == 302


def test_removal_form_rate_limits_excessive_posts(path):
    import privacy
    c = client()
    for i in range(privacy.REMOVE_MAX_ATTEMPTS):
        res = c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": f"User {i}",
                                              "requester_email": f"u{i}@example.com"})
        assert res.status_code in (200, 302)
    blocked = c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "Spam",
                                              "requester_email": "spam@example.com"})
    assert blocked.status_code == 429
    assert b"Too many removal requests" in blocked.data


def test_rate_limit_ignores_spoofed_x_forwarded_for(path):
    c = client()
    for i in range(app_module.LOGIN_MAX_ATTEMPTS):
        res = c.post("/login", data={"email": "stu@example.com", "password": "wrong"},
                     headers={"X-Forwarded-For": f"10.0.0.{i}"})
        assert res.status_code == 200
    blocked = c.post("/login", data={"email": "stu@example.com", "password": "wrong"},
                     headers={"X-Forwarded-For": "10.0.0.99"})
    assert blocked.status_code == 429


def test_decline_keeps_profile_hidden_while_another_request_is_pending(path):
    c = client()
    c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "A", "requester_email": "a@example.com"})
    c.post("/privacy/remove", data={"alumni_id": "11", "requester_name": "B", "requester_email": "b@example.com"})
    rids = [r[0] for r in q(path, "SELECT id FROM removal_requests ORDER BY id")]
    assert len(rids) == 2
    assert q(path, "SELECT profile_hidden FROM alumni_profiles WHERE id = 11")[0][0] == 1
    admin = client(ADMIN)
    admin.post(f"/privacy/admin/removals/{rids[0]}", data={"action": "decline"})
    assert q(path, "SELECT profile_hidden FROM alumni_profiles WHERE id = 11")[0][0] == 1
    admin.post(f"/privacy/admin/removals/{rids[1]}", data={"action": "decline"})
    assert q(path, "SELECT profile_hidden FROM alumni_profiles WHERE id = 11")[0][0] == 0


def test_unapproved_claimant_deleting_account_does_not_erase_scraped_profile(path):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO users (id, name, email, password_hash, role) VALUES (9, 'Fake', 'fake@example.com', ?, 'alumni')",
                 (generate_password_hash("password123"),))
    conn.execute("UPDATE alumni_profiles SET source_url = 'https://example.edu/scraped', user_id = 9, verified = 0 WHERE id = 11")
    conn.commit()
    conn.close()

    client(9).post("/privacy/delete-account", data={"password": "password123", "confirm": "1"})
    row = q(path, "SELECT name, user_id, verified FROM alumni_profiles WHERE id = 11")[0]
    assert (row["name"], row["user_id"], row["verified"]) == ("Scraped Person", None, 0)
    assert q(path, "SELECT COUNT(*) FROM suppressed_people WHERE name_key = 'scraped person'")[0][0] == 0
    assert q(path, "SELECT COUNT(*) FROM users WHERE id = 9")[0][0] == 0
