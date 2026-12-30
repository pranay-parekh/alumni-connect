"""Alumni Connect: the real app. It reads the same alumni.db your scraper writes to.

Run:  pip install flask flask-login flask-wtf python-dotenv
      python app.py
"""
import os
import sqlite3
from contextlib import closing
from datetime import date

from dotenv import load_dotenv
load_dotenv()

from flask import (Blueprint, Flask, abort, flash, redirect, render_template,
                   request, url_for)
from flask_login import (LoginManager, UserMixin, current_user, login_required,
                         login_user, logout_user)
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from admin import bp as admin_bp
from bootstrap_db import ensure_db
from chat import bp as chat_bp
from decisions_recommend import recommend_hybrid
from privacy import bp as privacy_bp, ensure_privacy_schema
from rate_limit import clear_hits, is_limited, record_hit
from scrape_alumni import JOBS_SCHEMA

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "alumni.db")
csrf = CSRFProtect()

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)   # wait for the scraper instead of "database is locked"
    conn.row_factory = sqlite3.Row
    return conn


# --------------------------------------------------------------- the bridge
# The scraper saves into `alumni_profiles` (column job_role). The pages expect a
# table called `alumni` (column role). This VIEW is a "window" that shows
# alumni_profiles under the names the pages expect, so neither side changes.
# The trigger lets admin.py / the claim page UPDATE through the window.
def ensure_schema():
    with closing(db()) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS mentorship_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            alumni_id INTEGER NOT NULL,
            message TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT (date('now')),
            FOREIGN KEY (student_id) REFERENCES users (id),
            FOREIGN KEY (alumni_id) REFERENCES alumni_profiles (id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mentorship_unique
            ON mentorship_requests (student_id, alumni_id);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            seen INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (request_id) REFERENCES mentorship_requests (id)
        );
        CREATE INDEX IF NOT EXISTS idx_messages_request ON messages (request_id, id);
        CREATE VIEW IF NOT EXISTS alumni AS
            SELECT p.id, COALESCE(p.name, u.name) AS name, p.department, p.batch_year,
                   p.company, p.job_role AS role, p.skills, p.bio, p.verified,
                   p.match_confidence AS confidence, p.source_url, p.user_id
            FROM alumni_profiles p LEFT JOIN users u ON u.id = p.user_id;
        CREATE TRIGGER IF NOT EXISTS alumni_update INSTEAD OF UPDATE ON alumni
        BEGIN
            UPDATE alumni_profiles
               SET verified = NEW.verified, company = NEW.company,
                   job_role = NEW.role, skills = NEW.skills, bio = NEW.bio
             WHERE id = OLD.id;
        END;

        -- Match score = how complete a profile is. Same formula as save() in scrape_alumni.py
        -- (0.40 + 0.12 per filled field of role, company, department, batch year, skills; max 0.98).
        -- Keeping it in the database means EVERY change (admin edit, alumni claiming a profile,
        -- the scraper) updates the score automatically.
        CREATE TRIGGER IF NOT EXISTS profile_confidence_update
        AFTER UPDATE OF job_role, company, department, batch_year, skills ON alumni_profiles
        BEGIN
            UPDATE alumni_profiles SET match_confidence = ROUND(MIN(0.98, 0.40 + 0.12 * (
                (COALESCE(NEW.job_role, '') <> '') + (COALESCE(NEW.company, '') <> '') +
                (COALESCE(NEW.department, '') <> '') + (COALESCE(NEW.batch_year, 0) <> 0) +
                (COALESCE(NEW.skills, '') <> ''))), 2)
             WHERE id = NEW.id;
        END;
        CREATE TRIGGER IF NOT EXISTS profile_confidence_insert
        AFTER INSERT ON alumni_profiles WHEN NEW.match_confidence IS NULL
        BEGIN
            UPDATE alumni_profiles SET match_confidence = ROUND(MIN(0.98, 0.40 + 0.12 * (
                (COALESCE(NEW.job_role, '') <> '') + (COALESCE(NEW.company, '') <> '') +
                (COALESCE(NEW.department, '') <> '') + (COALESCE(NEW.batch_year, 0) <> 0) +
                (COALESCE(NEW.skills, '') <> ''))), 2)
             WHERE id = NEW.id;
        END;
        """)
        conn.executescript(JOBS_SCHEMA)   # admin "Scrape a page" history
        if "seen" not in {r[1] for r in conn.execute("PRAGMA table_info(messages)")}:
            conn.execute("ALTER TABLE messages ADD COLUMN seen INTEGER NOT NULL DEFAULT 0")
        # Student profile columns used by the recommender (added once, safe to re-run)
        have = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        for col in ("skills", "interests", "branch"):
            if col not in have:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
        ensure_privacy_schema(conn)   # open_to_mentoring, profile_hidden, removal requests, block-list
        conn.commit()


def my_profile_id(user_id, approved_only=False):
    with closing(db()) as conn:
        sql = "SELECT id FROM alumni_profiles WHERE user_id = ?" + (" AND verified = 1" if approved_only else "")
        row = conn.execute(sql, (user_id,)).fetchone()
    return row["id"] if row else None


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") \
            and not any(c in target for c in "\\\t\r\n"):
        return target
    return None


# --------------------------------------------------------------------- auth
class User(UserMixin):
    def __init__(self, row):
        self.id = str(row["id"])
        self.name, self.email, self.role = row["name"], row["email"], row["role"]


auth = Blueprint("auth", __name__)


LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 15 * 60


@auth.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if is_limited("login", LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS):
            flash("Too many failed login attempts. Please wait a few minutes and try again.", "error")
            return render_template("login.html"), 429
        email = request.form.get("email", "").strip().lower()
        with closing(db()) as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            clear_hits("login")
            login_user(User(row))
            if row["role"] == "admin":
                home = url_for("admin.dashboard")
            elif row["role"] == "alumni":
                home = url_for("connections.my_requests" if my_profile_id(row["id"], approved_only=True) else "auth.claim_profile")
            else:
                home = url_for("search.index")
            return redirect(safe_next(request.form.get("next")) or home)
        record_hit("login", LOGIN_WINDOW_SECONDS)
        flash("That email and password don't match.", "error")
    return render_template("login.html")


@auth.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        role = request.form.get("role")
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if role not in ("student", "alumni") or not name or not email:
            flash("Fill in every field.", "error")
        elif len(password) < 8:
            flash("Use a password of at least 8 characters.", "error")
        elif password != request.form.get("confirm_password"):
            flash("The passwords don't match.", "error")
        elif not request.form.get("agree_privacy"):
            flash("Please tick the box to accept the privacy notice.", "error")
        else:
            try:
                with closing(db()) as conn, conn:
                    conn.execute(
                        "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                        (name, email, generate_password_hash(password), role))
                flash("Account created. Log in to continue.", "success")
                return redirect(url_for("auth.login"))
            except sqlite3.IntegrityError:
                flash("That email is already registered.", "error")
    return render_template("register.html")


@auth.route("/logout")
def logout():
    logout_user()
    flash("You are logged out.", "info")
    return redirect(url_for("auth.login"))


@auth.route("/claim", methods=["GET", "POST"])
@login_required
def claim_profile():
    if current_user.role != "alumni":
        flash("Only alumni accounts have a profile to edit.", "error")
        return redirect(url_for("search.index"))
    uid = int(current_user.id)
    pid = my_profile_id(uid)

    if request.method == "POST":
        with closing(db()) as conn, conn:
            if request.form.get("create_new"):  # not in the scraped list: start a blank profile
                if pid is None:                 # (ignored if a profile already exists, e.g. double-click)
                    conn.execute("INSERT INTO alumni_profiles (user_id, name, verified) VALUES (?, ?, 0)",
                                 (uid, current_user.name))
                    flash("Profile created. Add your details below.", "success")
            elif pid is None:  # step 1: "This is me" (only unclaimed, scraped rows)
                cur = conn.execute(
                    "UPDATE alumni_profiles SET user_id = ?, verified = 0 "   # claimed => back to admin review
                    "WHERE id = ? AND user_id IS NULL AND COALESCE(verified, 0) >= 0",
                    (uid, request.form.get("alumni_id")))
                flash("Profile linked. Add your details below." if cur.rowcount
                      else "That profile was already claimed.", "success" if cur.rowcount else "error")
            else:            # step 2: fill in details and queue for admin review
                company = request.form.get("company", "").strip()
                role = request.form.get("role", "").strip()
                skills = request.form.get("skills", "").strip()
                bio = request.form.get("bio", "").strip()
                department = request.form.get("department", "").strip()
                year = request.form.get("batch_year", "").strip()
                if (len(company) > 120 or len(role) > 120 or len(department) > 120
                        or len(skills) > 300 or len(bio) > 600):
                    flash("One of the fields is too long.", "error")
                elif year and not (year.isdigit() and len(year) == 4 and 1950 <= int(year) <= date.today().year + 6):
                    flash("Batch year should be a 4-digit year like 2022 (or leave it empty).", "error")
                else:
                    conn.execute(
                        "UPDATE alumni_profiles SET company = ?, job_role = ?, skills = ?, bio = ?, "
                        "department = ?, batch_year = ?, verified = 0 WHERE id = ?",
                        (company or None, role or None, skills or None, bio or None,
                         department or None, int(year) if year else None, pid))
                    flash("Profile saved. An admin will review it.", "success")
        return redirect(url_for("auth.claim_profile"))

    with closing(db()) as conn:
        if pid is None:
            tokens = [t for t in current_user.name.split()
                      if t.rstrip(".").lower() not in ("dr", "mr", "ms", "mrs", "prof") and len(t.rstrip(".")) > 1]
            first = tokens[0] if tokens else current_user.name.split()[0]
            candidates = conn.execute(
                "SELECT * FROM alumni WHERE user_id IS NULL AND COALESCE(verified, 0) >= 0 AND name LIKE ?",
                (f"%{first}%",)).fetchall()
            return render_template("claim.html", alumnus=None, candidates=candidates)
        alumnus = conn.execute("SELECT * FROM alumni WHERE id = ?", (pid,)).fetchone()
    return render_template("claim.html", alumnus=alumnus)


# ------------------------------------------------------------------- search
search = Blueprint("search", __name__)


@search.route("/")
def index():
    q = request.args.get("q", "").strip()
    sql, args = "SELECT * FROM alumni WHERE verified = 1 AND COALESCE(profile_hidden, 0) = 0", []
    if q:
        sql += " AND (name LIKE ? OR company LIKE ? OR role LIKE ? OR skills LIKE ?)"
        args += [f"%{q}%"] * 4
    if request.args.get("department"):
        sql += " AND department = ?"
        args.append(request.args["department"])
    if request.args.get("batch_year"):
        sql += " AND batch_year = ?"
        args.append(request.args["batch_year"])
    page = max(request.args.get("page", 1, type=int), 1)
    with closing(db()) as conn:
        total = conn.execute("SELECT COUNT(*)" + sql[len("SELECT *"):], args).fetchone()[0]
        pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        page = min(page, pages)
        rows = conn.execute(sql + " ORDER BY batch_year DESC, name LIMIT ? OFFSET ?",
                            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        departments = [r[0] for r in conn.execute(
            "SELECT DISTINCT department FROM alumni WHERE verified = 1 AND department IS NOT NULL ORDER BY department")]
        years = [r[0] for r in conn.execute(
            "SELECT DISTINCT batch_year FROM alumni WHERE verified = 1 AND batch_year IS NOT NULL ORDER BY batch_year DESC")]
    qargs = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("search.html", alumni=rows, departments=departments, batch_years=years,
                           total=total, page=page, pages=pages, qargs=qargs)


@search.route("/alumni/<int:alumni_id>")
def profile(alumni_id):
    with closing(db()) as conn:
        alumnus = conn.execute("SELECT * FROM alumni WHERE id = ?", (alumni_id,)).fetchone()
        if alumnus is None:
            abort(404)
        is_own = current_user.is_authenticated and alumnus["user_id"] == int(current_user.id)
        is_admin = current_user.is_authenticated and current_user.role == "admin"
        if (alumnus["verified"] != 1 or alumnus["profile_hidden"]) and not (is_own or is_admin):
            abort(404)
        existing = None
        if current_user.is_authenticated and current_user.role == "student":
            existing = conn.execute(
                "SELECT * FROM mentorship_requests WHERE student_id = ? AND alumni_id = ? ORDER BY id DESC",
                (int(current_user.id), alumni_id)).fetchone()
    return render_template("profile.html", alumnus=alumnus, existing_request=existing, is_own_profile=is_own)


# -------------------------------------------------------------- connections
connections = Blueprint("connections", __name__)


@connections.route("/alumni/<int:alumni_id>/request", methods=["POST"])
@login_required
def send_request(alumni_id):
    if current_user.role != "student":
        abort(403)
    message = request.form.get("message", "").strip()[:500]
    with closing(db()) as conn, conn:
        person = conn.execute(
            "SELECT name, open_to_mentoring FROM alumni WHERE id = ? AND verified = 1 AND COALESCE(profile_hidden, 0) = 0",
            (alumni_id,)).fetchone()
        if person is None:
            abort(404)
        if person["open_to_mentoring"] == 0:
            flash(f"{person['name']} isn't accepting new requests right now.", "info")
            return redirect(url_for("search.profile", alumni_id=alumni_id))
        dup = conn.execute("SELECT 1 FROM mentorship_requests WHERE student_id = ? AND alumni_id = ?",
                           (int(current_user.id), alumni_id)).fetchone()
        if not message:
            flash("Write a short message before sending.", "error")
        elif dup:
            flash("You already sent a request to this alumnus.", "error")
        else:
            try:
                conn.execute("INSERT INTO mentorship_requests (student_id, alumni_id, message) VALUES (?, ?, ?)",
                             (int(current_user.id), alumni_id, message))
                flash(f"Request sent to {person['name']}.", "success")
            except sqlite3.IntegrityError:
                flash("You already sent a request to this alumnus.", "error")
    return redirect(url_for("search.profile", alumni_id=alumni_id))


@connections.route("/requests")
@login_required
def my_requests():
    if current_user.role == "admin":
        flash("Admins don't send or receive requests.", "info")
        return redirect(url_for("admin.dashboard"))
    # Join the alumni's user account so we can show their email on acceptance.
    # alumni_email is only shown when status = 'accepted' (the alumnus's consent).
    base = ("SELECT r.id, r.status, r.message, r.created_at, r.alumni_id, "
            "a.name AS alumni_name, a.role AS alumni_role, a.company AS alumni_company, "
            "u.name AS student_name, "
            "(SELECT COUNT(*) FROM messages m WHERE m.request_id = r.id AND m.seen = 0 "
            "AND m.sender_id != ?) AS unread, "
            "CASE WHEN r.status = 'accepted' THEN au.email ELSE NULL END AS alumni_email "
            "FROM mentorship_requests r JOIN alumni a ON a.id = r.alumni_id "
            "JOIN users u ON u.id = r.student_id "
            "LEFT JOIN users au ON au.id = a.user_id ")
    with closing(db()) as conn:
        if current_user.role == "student":
            rows = conn.execute(base + "WHERE r.student_id = ? ORDER BY r.id DESC", (int(current_user.id), int(current_user.id))).fetchall()
        else:
            pid = my_profile_id(int(current_user.id), approved_only=True)
            if pid is None:
                flash("You need an approved profile before you can see requests.", "info")
                return redirect(url_for("auth.claim_profile"))
            rows = conn.execute(base + "WHERE r.alumni_id = ? ORDER BY r.id DESC", (int(current_user.id), pid)).fetchall()
    return render_template("requests.html", requests=rows)


@connections.route("/requests/<int:request_id>/respond", methods=["POST"])
@login_required
def respond(request_id):
    pid = my_profile_id(int(current_user.id), approved_only=True) if current_user.role == "alumni" else None
    action = request.form.get("action")
    with closing(db()) as conn, conn:
        target = conn.execute("SELECT * FROM mentorship_requests WHERE id = ?", (request_id,)).fetchone()
        if target is None or pid is None or target["alumni_id"] != pid:
            abort(403)
        if action in ("accept", "reject") and target["status"] == "pending":
            status = "accepted" if action == "accept" else "rejected"
            conn.execute("UPDATE mentorship_requests SET status = ? WHERE id = ?", (status, request_id))
            flash(f"Request {status}.", "success")
    return redirect(url_for("connections.my_requests"))


@connections.route("/requests/<int:request_id>/withdraw", methods=["POST"])
@login_required
def withdraw(request_id):
    with closing(db()) as conn, conn:
        done = conn.execute("DELETE FROM mentorship_requests WHERE id = ? AND student_id = ? AND status = 'pending'",
                            (request_id, int(current_user.id))).rowcount
    flash("Request withdrawn." if done else "That request can't be withdrawn.", "success" if done else "error")
    return redirect(url_for("connections.my_requests"))


# ---------------------------------------------------------------- recommend
recommend_bp = Blueprint("recommend", __name__)


@recommend_bp.route("/recommend", methods=["GET", "POST"])
@login_required
def recommend_page():
    if current_user.role != "student":
        flash("Recommendations are for student accounts.", "info")
        return redirect(url_for("search.index"))
    uid = int(current_user.id)

    if request.method == "POST":  # save the student's profile, then show fresh results
        with closing(db()) as conn, conn:
            conn.execute("UPDATE users SET skills = ?, interests = ?, branch = ? WHERE id = ?",
                         (request.form.get("skills", "").strip()[:300],
                          request.form.get("interests", "").strip()[:300],
                          request.form.get("branch", "").strip()[:100], uid))
        flash("Profile saved.", "success")
        return redirect(url_for("recommend.recommend_page"))

    with closing(db()) as conn:
        me = conn.execute("SELECT skills, interests, branch FROM users WHERE id = ?", (uid,)).fetchone()
        approved = conn.execute(
            "SELECT * FROM alumni WHERE verified = 1 AND COALESCE(profile_hidden, 0) = 0 "
            "AND COALESCE(open_to_mentoring, 1) = 1").fetchall()
    has_profile = any((me["skills"], me["interests"], me["branch"]))
    results = recommend_hybrid(me, approved, top_n=5) if has_profile else []
    return render_template("recommend.html", me=me, results=results, has_profile=has_profile)


# ---------------------------------------------------------------- app set-up
PAGE_SIZE = 24   # alumni cards per page in search


def create_app():
    app = Flask(__name__)
    secret = os.getenv("SECRET_KEY")
    if not secret:
        raise RuntimeError("SECRET_KEY is not set. Add SECRET_KEY=<long random text> to the .env file "
                           '(make one with: python -c "import secrets; print(secrets.token_hex(32))").')
    app.config.update(
        SECRET_KEY=secret,
        DATABASE=DB_PATH,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,   # the JSON/CSV import cannot be bigger than 5 MB
    )
    csrf.init_app(app)
    from admin import scrape_callback
    csrf.exempt(scrape_callback)
    if os.getenv("BEHIND_PROXY"):   # set on Render/PythonAnywhere so each visitor keeps their own IP
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    app.jinja_env.finalize = lambda value: "" if value is None else value   # empty fields show nothing, not "None"
    ensure_db()        # fresh server with no alumni.db? restore the demo DB first
    ensure_schema()

    manager = LoginManager(app)
    manager.login_view = "auth.login"
    manager.login_message = "Log in to see that page."
    manager.login_message_category = "info"

    @manager.user_loader
    def load_user(user_id):
        with closing(db()) as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return User(row) if row else None

    for bp in (auth, search, connections, recommend_bp, admin_bp, privacy_bp, chat_bp):
        app.register_blueprint(bp)
    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=False)