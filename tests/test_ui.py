"""UI behaviour: pagination, no stray "None" text, labelled mobile tables.
Throw-away database only, never your real alumni.db.  Run:  pytest -q"""
import os
import re
import sqlite3
import sys

import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as app_module  # noqa: E402
from bootstrap_db import EMPTY_SCHEMA  # noqa: E402

ADMIN = 3


@pytest.fixture()
def path(tmp_path, monkeypatch):
    p = str(tmp_path / "ui.db")
    conn = sqlite3.connect(p)
    conn.executescript(EMPTY_SCHEMA)
    conn.execute("INSERT INTO users (id, name, email, password_hash, role) VALUES (?,?,?,?,?)",
                 (ADMIN, "Admin", "admin@example.com", generate_password_hash("password123"), "admin"))
    # 30 approved profiles (24 per page in search), one of them with no department and no batch year
    conn.executemany("INSERT INTO alumni_profiles (id, name, department, batch_year, company, job_role, verified) "
                     "VALUES (?,?,?,?,?,?,1)",
                     [(100 + i, f"Person {i:02d}", "Physics", 2000 + i % 20, "Acme", "Engineer") for i in range(29)])
    conn.execute("INSERT INTO alumni_profiles (id, name, verified) VALUES (129, 'Nobody Known', 1)")
    # 60 waiting for review (50 per admin page)
    conn.executemany("INSERT INTO alumni_profiles (id, name, verified) VALUES (?,?,0)",
                     [(200 + i, f"Waiting {i:02d}") for i in range(60)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(app_module, "DB_PATH", p)
    app_module.app.config.update(DATABASE=p, WTF_CSRF_ENABLED=False, TESTING=True)
    app_module.ensure_schema()
    return p


def client(uid=None):
    c = app_module.app.test_client()
    if uid:
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
    return c


def cards(html):
    return len(re.findall(r'<article class="alum"', html))


def row_boxes(html):
    return len(re.findall(r'<input type="checkbox" name="ids"', html))   # one per profile row


def test_search_is_paginated_and_junk_page_numbers_are_safe(path):
    c = client()
    page1 = c.get("/").get_data(as_text=True)
    assert cards(page1) == 24 and "30 alumni" in page1 and "Page 1 of 2" in page1 and "Next" in page1
    page2 = c.get("/?page=2").get_data(as_text=True)
    assert cards(page2) == 6 and "Previous" in page2
    assert cards(c.get("/?page=99").get_data(as_text=True)) == 6      # past the end: clamped to the last page
    assert cards(c.get("/?page=abc").get_data(as_text=True)) == 24    # nonsense: first page
    assert cards(c.get("/?page=-4").get_data(as_text=True)) == 24


def test_filters_survive_paging_links(path):
    html = client().get("/?department=Physics&page=1").get_data(as_text=True)
    assert 'href="/?department=Physics&amp;page=2"' in html


def test_missing_values_never_print_the_word_none(path):
    c = client()
    home = c.get("/?page=2").get_data(as_text=True) + c.get("/").get_data(as_text=True)
    profile = c.get("/alumni/129").get_data(as_text=True)
    for html in (home, profile):
        assert "None" not in html
    assert "Batch unknown" in home and "Batch unknown" in profile


def test_admin_list_is_paginated_and_returns_to_the_same_page(path):
    admin = client(ADMIN)
    first = admin.get("/admin/?view=pending").get_data(as_text=True)
    assert row_boxes(first) == 50 and "Showing 1" in first and "of 60" in first
    assert row_boxes(admin.get("/admin/?view=pending&page=2").get_data(as_text=True)) == 10
    # approving a row while on page 2 sends the admin back to page 2, not to page 1
    reply = admin.post("/admin/250/verify", data={"action": "approve", "view": "pending", "page": "2"})
    assert reply.status_code == 302 and "page=2" in reply.headers["Location"]


def test_admin_tables_carry_labels_for_the_phone_layout(path):
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO removal_requests (alumni_id, requester_name, requester_email) VALUES (129, 'X', 'x@example.com')")
    conn.commit()
    conn.close()
    html = client(ADMIN).get("/privacy/admin/removals").get_data(as_text=True)
    for label in ("When", "Profile", "Requester", "Details", "Status"):
        assert f'data-label="{label}"' in html
