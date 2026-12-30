"""Privacy features: what people can see, hide, export and delete.

Everything privacy-related lives in this one file so it is easy to explain and to test.

  For alumni      /privacy/settings      hide my profile, pause new requests
  For everyone    /privacy/export        download my data as JSON
                  /privacy/delete-account  delete my account (password needed)
  For anyone      /privacy/remove        "please remove my scraped profile" form
                  /privacy                the privacy notice
  For admins      /privacy/admin/removals  review removal requests (erase / decline)

How a removal works (in plain words):
  1. Someone asks for removal. The profile is HIDDEN straight away (like putting a "closed" sign up
     while the manager checks the request).
  2. An admin either ERASES it (all personal fields are wiped and the name goes on a block-list so a
     later scrape cannot bring the person back) or DECLINES it (the profile is shown again).
"""
import json
import os
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlparse

from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required, logout_user
from werkzeug.security import check_password_hash

from admin import admin_required
from rate_limit import is_limited, record_hit
from scrape_alumni import _plain_name   # same name clean-up the scraper uses, so the block-list matches

bp = Blueprint("privacy", __name__, url_prefix="/privacy")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_OPEN_REQUESTS_PER_EMAIL = 5
REMOVE_MAX_ATTEMPTS = 3
REMOVE_WINDOW_SECONDS = 60 * 60

# ------------------------------------------------------------------ database
PRIVACY_TABLES = """
CREATE TABLE IF NOT EXISTS removal_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alumni_id INTEGER,                         -- may be empty if the person only typed a name/link
    requester_name TEXT NOT NULL,
    requester_email TEXT NOT NULL,
    details TEXT,
    status TEXT NOT NULL DEFAULT 'pending',    -- pending / erased / declined / handled
    auto_hidden INTEGER NOT NULL DEFAULT 0,    -- 1 = WE hid the profile when the request came in
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    handled_at TEXT,
    handled_by INTEGER
);
CREATE TABLE IF NOT EXISTS suppressed_people (   -- names the scraper must never add again
    name_key TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# Same view and trigger as app.py, plus the two new privacy columns.
REBUILD_VIEW = """
BEGIN;
DROP TRIGGER IF EXISTS alumni_update;
DROP VIEW IF EXISTS alumni;
CREATE VIEW alumni AS
    SELECT p.id, COALESCE(p.name, u.name) AS name, p.department, p.batch_year,
           p.company, p.job_role AS role, p.skills, p.bio, p.verified,
           p.match_confidence AS confidence, p.source_url, p.user_id,
           p.open_to_mentoring, p.profile_hidden
    FROM alumni_profiles p LEFT JOIN users u ON u.id = p.user_id;
CREATE TRIGGER alumni_update INSTEAD OF UPDATE ON alumni
BEGIN
    UPDATE alumni_profiles
       SET verified = NEW.verified, company = NEW.company,
           job_role = NEW.role, skills = NEW.skills, bio = NEW.bio
     WHERE id = OLD.id;
END;
COMMIT;
"""


def ensure_privacy_schema(conn):
    """Safe to run on every start-up: adds what is missing, never drops data."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(alumni_profiles)")}
    if "open_to_mentoring" not in have:
        conn.execute("ALTER TABLE alumni_profiles ADD COLUMN open_to_mentoring INTEGER NOT NULL DEFAULT 1")
    if "profile_hidden" not in have:
        conn.execute("ALTER TABLE alumni_profiles ADD COLUMN profile_hidden INTEGER NOT NULL DEFAULT 0")
    conn.executescript(PRIVACY_TABLES)
    view_cols = {r[1] for r in conn.execute("PRAGMA table_info(alumni)")}
    if "profile_hidden" not in view_cols:      # old view without the new columns: rebuild it once
        conn.executescript(REBUILD_VIEW)


def _connect():
    conn = sqlite3.connect(current_app.config["DATABASE"], timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def delete_messages(conn, column, value):
    """Delete the chats of every request matching column = value (column is always a fixed name from this file)."""
    conn.execute(f"DELETE FROM messages WHERE request_id IN (SELECT id FROM mentorship_requests WHERE {column} = ?)",
                 (value,))


def erase_profile(conn, pid):
    """Wipe a profile's personal data, block the name from being scraped again, and close its requests.
    The (empty) row stays so old mentorship requests keep a valid link. Call inside `with conn:`."""
    row = conn.execute("SELECT name FROM alumni_profiles WHERE id = ?", (pid,)).fetchone()
    if row is None:
        return False
    key = _plain_name(row["name"])
    if key and key != "[removed]":
        conn.execute("INSERT OR IGNORE INTO suppressed_people (name_key) VALUES (?)", (key,))
    conn.execute(
        "UPDATE alumni_profiles SET name = '[removed]', company = NULL, job_role = NULL, department = NULL, "
        "batch_year = NULL, skills = NULL, bio = NULL, source_url = NULL, raw_designation = NULL, "
        "user_id = NULL, verified = -1, profile_hidden = 1 WHERE id = ?", (pid,))
    delete_messages(conn, "alumni_id", pid)
    conn.execute("UPDATE mentorship_requests SET status = 'rejected' WHERE alumni_id = ? AND status = 'pending'",
                 (pid,))
    return True


# ------------------------------------------------------ template helpers
@bp.app_template_filter("source_host")
def source_host(url):
    """'https://www.example.edu/alumni/x' -> 'example.edu' (we show where data came from, not the full link)."""
    host = urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


@bp.app_context_processor
def inject_pending_removals():
    """Lets admin.html show 'Removal requests (3)' without touching admin.py."""
    try:
        if current_user.is_authenticated and current_user.role == "admin":
            with closing(_connect()) as conn:
                n = conn.execute("SELECT COUNT(*) FROM removal_requests WHERE status = 'pending'").fetchone()[0]
            return {"pending_removals": n}
    except (sqlite3.Error, RuntimeError):
        pass
    return {"pending_removals": 0}


# --------------------------------------------------------------- the notice
@bp.route("/")
def notice():
    return render_template("privacy_notice.html", contact=os.getenv("PRIVACY_CONTACT", ""))


# ------------------------------------------------- settings (alumni toggles)
@bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    uid = int(current_user.id)
    with closing(_connect()) as conn:
        prof = conn.execute(
            "SELECT id, name, verified, open_to_mentoring, profile_hidden FROM alumni_profiles WHERE user_id = ?",
            (uid,)).fetchone()

    if request.method == "POST":
        if prof is None:
            flash("You have no alumni profile to change yet.", "info")
        else:
            with closing(_connect()) as conn, conn:
                conn.execute("UPDATE alumni_profiles SET open_to_mentoring = ?, profile_hidden = ? WHERE id = ?",
                             (1 if request.form.get("open_to_mentoring") else 0,
                              1 if request.form.get("profile_hidden") else 0, prof["id"]))
            flash("Privacy settings saved.", "success")
        return redirect(url_for("privacy.settings"))

    return render_template("privacy_settings.html", prof=prof)


# ------------------------------------------------------------ export my data
@bp.route("/export")
@login_required
def export_my_data():
    uid = int(current_user.id)
    with closing(_connect()) as conn:
        user = conn.execute("SELECT name, email, role, skills, interests, branch FROM users WHERE id = ?",
                            (uid,)).fetchone()
        prof = conn.execute("SELECT * FROM alumni_profiles WHERE user_id = ?", (uid,)).fetchone()
        sent = conn.execute(
            "SELECT r.message, r.status, r.created_at, a.name AS alumnus FROM mentorship_requests r "
            "LEFT JOIN alumni a ON a.id = r.alumni_id WHERE r.student_id = ? ORDER BY r.id", (uid,)).fetchall()
        got = [] if prof is None else conn.execute(
            "SELECT r.message, r.status, r.created_at, u.name AS student FROM mentorship_requests r "
            "JOIN users u ON u.id = r.student_id WHERE r.alumni_id = ? ORDER BY r.id", (prof["id"],)).fetchall()
        chats = conn.execute("SELECT request_id, body, created_at FROM messages WHERE sender_id = ? ORDER BY id",
                             (uid,)).fetchall()
    data = {"messages_sent": [dict(r) for r in chats],
            "account": dict(user) if user else None,
            "alumni_profile": dict(prof) if prof else None,
            "requests_sent": [dict(r) for r in sent],
            "requests_received": [dict(r) for r in got]}
    return Response(json.dumps(data, indent=2, ensure_ascii=False, default=str), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=alumni-connect-my-data.json"})


# ----------------------------------------------------------- delete account
@bp.route("/delete-account", methods=["POST"])
@login_required
def delete_account():
    if current_user.role == "admin":
        flash("Admin accounts can't be deleted here.", "error")
        return redirect(url_for("privacy.settings"))
    if not request.form.get("confirm"):
        flash("Tick the box to confirm that you want to delete your account.", "error")
        return redirect(url_for("privacy.settings"))
    uid = int(current_user.id)
    with closing(_connect()) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (uid,)).fetchone()
        if row is None or not check_password_hash(row["password_hash"], request.form.get("password", "")):
            flash("That password isn't right, so nothing was deleted.", "error")
            return redirect(url_for("privacy.settings"))
        with conn:
            prof = conn.execute("SELECT id, verified, source_url FROM alumni_profiles WHERE user_id = ?", (uid,)).fetchone()
            if prof:
                if prof["verified"] == 1:
                    erase_profile(conn, prof["id"])
                elif prof["source_url"]:
                    # Unapproved claimant on a scraped profile: unlink without erasing or block-listing the real person
                    conn.execute("UPDATE alumni_profiles SET user_id = NULL WHERE id = ?", (prof["id"],))
                else:
                    # Unapproved self-created profile: remove it without adding the name to the scraper block-list
                    delete_messages(conn, "alumni_id", prof["id"])
                    conn.execute("DELETE FROM mentorship_requests WHERE alumni_id = ?", (prof["id"],))
                    conn.execute("DELETE FROM alumni_profiles WHERE id = ?", (prof["id"],))
            delete_messages(conn, "student_id", uid)
            conn.execute("DELETE FROM mentorship_requests WHERE student_id = ?", (uid,))
            conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    logout_user()
    flash("Your account and personal data have been deleted.", "success")
    return redirect(url_for("search.index"))


# ------------------------------------------------ "remove my profile" (public)
@bp.route("/remove", methods=["GET", "POST"])
def request_removal():
    raw = request.values.get("alumni_id", "")
    alumni_id, target = (int(raw) if raw.isdigit() else None), None
    if alumni_id:
        with closing(_connect()) as conn:
            target = conn.execute(
                "SELECT id, name, verified, profile_hidden FROM alumni_profiles WHERE id = ?", (alumni_id,)).fetchone()
        if target is None:
            alumni_id = None

    if request.method == "POST":
        if is_limited("privacy_remove", REMOVE_MAX_ATTEMPTS, REMOVE_WINDOW_SECONDS):
            flash("Too many removal requests from this network. Please wait a bit and try again.", "error")
            shown = (target["name"] if target is not None and target["verified"] == 1 else None)
            return render_template("privacy_remove.html", alumni_id=alumni_id, target_name=shown,
                                   has_target=target is not None), 429
        name = request.form.get("requester_name", "").strip()[:120]
        email = request.form.get("requester_email", "").strip().lower()[:200]
        details = request.form.get("details", "").strip()[:500]
        if not name or not EMAIL_RE.match(email):
            flash("Enter your name and a valid email address so we can reach you.", "error")
        elif alumni_id is None and len(details) < 10:
            flash("Tell us which profile you mean: its name and, if you have it, the link.", "error")
        else:
            with closing(_connect()) as conn, conn:
                open_now = conn.execute(
                    "SELECT COUNT(*) FROM removal_requests WHERE requester_email = ? AND status = 'pending'",
                    (email,)).fetchone()[0]
                dup = alumni_id and conn.execute(
                    "SELECT 1 FROM removal_requests WHERE alumni_id = ? AND requester_email = ? AND status = 'pending'",
                    (alumni_id, email)).fetchone()
                if open_now >= MAX_OPEN_REQUESTS_PER_EMAIL:
                    flash("You already have several open requests. Please wait for an admin to review them.", "error")
                elif dup:
                    flash("We already have your request for this profile.", "info")
                else:
                    hid = 0
                    if target is not None and not target["profile_hidden"]:
                        conn.execute("UPDATE alumni_profiles SET profile_hidden = 1 WHERE id = ?", (alumni_id,))
                        hid = 1
                    conn.execute(
                        "INSERT INTO removal_requests (alumni_id, requester_name, requester_email, details, auto_hidden) "
                        "VALUES (?, ?, ?, ?, ?)", (alumni_id, name, email, details or None, hid))
                    record_hit("privacy_remove", REMOVE_WINDOW_SECONDS)
                    flash("Request received. " + ("The profile is hidden while an admin reviews it."
                                                   if target is not None else "An admin will review it."), "success")
                    return redirect(url_for("privacy.notice"))

    shown = (target["name"] if target is not None and target["verified"] == 1 else None)
    return render_template("privacy_remove.html", alumni_id=alumni_id, target_name=shown,
                           has_target=target is not None)


# -------------------------------------------------------------- admin review
@bp.route("/admin/removals")
@admin_required
def admin_removals():
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT r.*, p.name AS profile_name, p.department AS profile_department, p.source_url AS profile_source "
            "FROM removal_requests r LEFT JOIN alumni_profiles p ON p.id = r.alumni_id "
            "ORDER BY (r.status = 'pending') DESC, r.id DESC LIMIT 100").fetchall()
    return render_template("admin_removals.html", rows=rows)


@bp.route("/admin/removals/<int:rid>", methods=["POST"])
@admin_required
def admin_removal_action(rid):
    action = request.form.get("action")
    with closing(_connect()) as conn, conn:
        req = conn.execute("SELECT * FROM removal_requests WHERE id = ?", (rid,)).fetchone()
        if req is None or req["status"] != "pending":
            flash("That request was already handled.", "info")
            return redirect(url_for("privacy.admin_removals"))
        if action == "erase":
            if not req["alumni_id"]:
                flash("This request names no profile. Remove it by hand, then choose 'Mark handled'.", "error")
                return redirect(url_for("privacy.admin_removals"))
            erase_profile(conn, req["alumni_id"])
            status = "erased"
            # anyone else who asked for the same profile is answered too
            conn.execute("UPDATE removal_requests SET status = 'erased', handled_at = datetime('now'), handled_by = ? "
                         "WHERE alumni_id = ? AND status = 'pending'", (int(current_user.id), req["alumni_id"]))
        elif action == "decline":
            if req["auto_hidden"] and req["alumni_id"]:
                other = conn.execute(
                    "SELECT id FROM removal_requests WHERE alumni_id = ? AND status = 'pending' AND id <> ? ORDER BY id LIMIT 1",
                    (req["alumni_id"], rid)).fetchone()
                if other:
                    # Keep the profile hidden until all open requests are reviewed; hand off the flag
                    conn.execute("UPDATE removal_requests SET auto_hidden = 1 WHERE id = ?", (other["id"],))
                else:
                    conn.execute("UPDATE alumni_profiles SET profile_hidden = 0 WHERE id = ? AND verified <> -1",
                                 (req["alumni_id"],))
            status = "declined"
        elif action == "done":
            status = "handled"
        else:
            flash("Choose an action.", "error")
            return redirect(url_for("privacy.admin_removals"))
        conn.execute("UPDATE removal_requests SET status = ?, handled_at = datetime('now'), handled_by = ? WHERE id = ?",
                     (status, int(current_user.id), rid))
    flash({"erased": "Profile erased and blocked from future scrapes.",
           "declined": "Request declined; the profile is visible again.",
           "handled": "Marked as handled."}[status], "success")
    return redirect(url_for("privacy.admin_removals"))
